"""Explicit, local commands. Chat output never enters this dispatcher."""

import os
import re
import shlex
import subprocess as sp
import time
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def bridge(name, tail, emit):
    if name == "/nb" and tail.strip() == "check-map":
        from jinja_aliases import local_bindings
        tasks, fields = local_bindings(ROOT / "private_map.json")
        emit(f"Local map validated ({len(tasks)} tasks, {len(fields)} fields)")
        return 0
    if name == "/nb" and tail.strip() == "files":
        missing = False
        for filename in ("config.json", "private_map.json"):
            present = (ROOT / filename).is_file()
            emit(f"{filename}  {'present' if present else 'missing'}")
            missing |= not present
        return int(missing)
    try:
        args = shlex.split(tail.replace(chr(92), chr(92) * 2))
    except ValueError:
        raise RuntimeError("Check the quotes in the command.") from None
    if name == "/app":
        args = ["app", "--detach"]
    elif name == "/scan":
        args = ["scan"] + args
    elif name != "/nb":
        raise RuntimeError("Unknown local command.")
    if not args or args[0].lower() == "chat":
        raise RuntimeError("Use /nb status or /nb --help. Nested chat is disabled.")
    # nb.cmd forwards %* to Python. Never allow cmd syntax or expansion in its arguments.
    if any(not arg or re.search(r'[\x00-\x1f"&|<>^%!()]', arg) for arg in args):
        raise RuntimeError("Unsupported shell character in local command.")
    launcher = ROOT / "nb.cmd"
    if not launcher.is_file():
        raise RuntimeError("Optional nb.cmd not installed beside Jinja.")
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    with sp.Popen(
        [str(launcher), *args],
        cwd=ROOT,
        stdin=sp.DEVNULL,
        stdout=sp.PIPE,
        stderr=sp.STDOUT,
        env=env,
        text=True,
        encoding="utf8",
        errors="replace",
    ) as child:
        for line in child.stdout:
            emit(line.rstrip("\r\n"))
        return child.wait()


# Explicit keyboard commands only. No window title is added to a chat or a prompt.
DESKTOP_HELP = (
    "/desktop windows\n"
    "/desktop focus|minimize|restore <HWND>\n"
    '/desktop open "folder or text file"   ·   Explorer or Notepad'
)
_PROTECTED_PORTS = frozenset({8787, 18765, 18766, 18768, 18770, 18779, 62192})
_DOCUMENTS = frozenset({".txt", ".md", ".rst", ".csv", ".tsv"})
_PRIVATE_TITLE = re.compile(
    r"(?i)(?<![a-z0-9])(?:bearer|authorization|cookie|api[ _-]?key|pass(?:word|phrase)|"
    r"secret|token|private[ _-]?key|recovery[ _-]?phrase|one[ -]?time code)(?![a-z0-9])|"
    r"(?:sk-|gh[pousr]_|github_pat_|eyJ)[\w.-]{6,}|[\w-]{30,}|"
    r"(?:https?|ftp)://[^\s]*[?@#]|[\w.-]+@[\w.-]+\.\w+"
)


def _safe_title(value):
    title = " ".join(
        "".join(c for c in value if not unicodedata.category(c).startswith("C")).split()
    )
    return "[private window]" if _PRIVATE_TITLE.search(title) else title[:140]


def _protected_pids():
    """Refresh both TCP families before any window action, including launcher ancestors."""
    try:
        import psutil
    except ImportError:
        raise RuntimeError("Window controls require psutil.") from None
    blocked = {0, 4, os.getpid()}
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if (
                conn.status == psutil.CONN_LISTEN
                and conn.laddr.port in _PROTECTED_PORTS
            ):
                if not conn.pid:
                    raise RuntimeError("Cannot verify the protected listener owners.")
                blocked.add(conn.pid)
                blocked.update(p.pid for p in psutil.Process(conn.pid).parents())
    except (OSError, psutil.Error):
        raise RuntimeError("Cannot verify the protected listener owners.") from None
    return blocked


class _Windows:
    """Minimal user32 bindings. HWNDs and callbacks must retain pointer width."""

    def __init__(self):
        import ctypes as ct
        from ctypes.wintypes import BOOL, DWORD, HWND, LPARAM, LPWSTR

        user = ct.WinDLL("user32", use_last_error=True)
        self.ct = ct
        self.callback = ct.WINFUNCTYPE(BOOL, HWND, LPARAM)

        def bind(name, result, *params):
            fn = getattr(user, name)
            fn.argtypes, fn.restype = params, result
            return fn

        self.enum = bind("EnumWindows", BOOL, self.callback, LPARAM)
        self.visible = bind("IsWindowVisible", BOOL, HWND)
        self.title = bind("GetWindowTextW", ct.c_int, HWND, LPWSTR, ct.c_int)
        self.owner = bind("GetWindowThreadProcessId", DWORD, HWND, ct.POINTER(DWORD))
        self.iconic = bind("IsIconic", BOOL, HWND)
        self.show = bind("ShowWindowAsync", BOOL, HWND, ct.c_int)
        self.activate = bind("SetForegroundWindow", BOOL, HWND)
        self.current = bind("GetForegroundWindow", HWND)

    def pid(self, hwnd):
        number = self.ct.wintypes.DWORD()
        self.owner(hwnd, self.ct.byref(number))
        return number.value

    def windows(self, blocked):
        handles = []

        @self.callback
        def collect(hwnd, _):
            handles.append(hwnd)
            return True

        if not self.enum(collect, 0):
            raise RuntimeError("Windows could not enumerate this desktop.")
        titles = {}
        buffer = self.ct.create_unicode_buffer(1024)
        for hwnd in handles:
            pid = self.pid(hwnd)
            if not self.visible(hwnd) or pid in blocked:
                continue
            if self.title(hwnd, buffer, len(buffer)):
                titles[hwnd] = (pid, _safe_title(buffer.value))
        return titles


def _desktop_open(value, workspace):
    path = Path(value)
    if (
        not value
        or path.drive.startswith("\\")
        or (path.drive and not path.is_absolute())
        or ":" in value[len(path.drive) :]
        or any(c in value for c in '\0\r\n"')
    ):
        raise RuntimeError("Choose a local folder or an ordinary text file.")
    try:
        path = (Path(workspace) / path).resolve(strict=True)
        if path.drive.startswith("\\"):
            raise RuntimeError("Network paths are unavailable.")
        if path.is_dir():
            viewer = "explorer.exe"
        elif path.suffix.lower() in _DOCUMENTS and path.is_file():
            viewer = "System32/notepad.exe"
        else:
            raise RuntimeError("Choose a folder or .txt, .md, .rst, .csv or .tsv file.")
        system = Path(os.environ["SystemRoot"])
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "SYSTEMROOT",
                "WINDIR",
                "TEMP",
                "TMP",
                "USERPROFILE",
                "APPDATA",
                "LOCALAPPDATA",
            }
        }
        sp.Popen(
            [str(system / viewer), str(path)],
            cwd=system,
            env=env,
            shell=False,
            stdin=sp.DEVNULL,
            stdout=sp.DEVNULL,
            stderr=sp.DEVNULL,
        )
    except (OSError, ValueError):
        raise RuntimeError("Could not open this local path.") from None
    return f"Open requested in {Path(viewer).stem}."


def desktop(tail, workspace):
    """Local window controls for a command explicitly typed by the operator."""
    action, _, value = tail.strip().partition(" ")
    action, value = action.lower(), value.strip()
    if action in ("", "help", "--help"):
        return DESKTOP_HELP
    if os.name != "nt":
        raise RuntimeError("Desktop commands require Windows.")
    if action == "open":
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        return _desktop_open(value, workspace)
    if action == "windows" and not value:
        hwnd = None
    elif action in ("focus", "minimize", "restore") and re.fullmatch(
        r"(?:0[xX][a-fA-F0-9]{1,16}|[0-9]{1,20})", value
    ):
        hwnd = int(value, 16 if value.lower().startswith("0x") else 10)
    else:
        raise RuntimeError(DESKTOP_HELP)
    api = _Windows()
    windows = api.windows(_protected_pids())
    if hwnd is None:
        return (
            "\n".join(
                f"0x{handle:X}   PID {pid}   {title}"
                for handle, (pid, title) in windows.items()
            )
            or "No eligible windows."
        )
    if hwnd not in windows:
        raise RuntimeError("Choose a visible, unprotected HWND from /desktop windows.")
    pid = windows[hwnd][0]
    if api.pid(hwnd) != pid or not api.visible(hwnd):
        raise RuntimeError("Window changed. Run /desktop windows again.")
    minimize = action == "minimize"
    if action != "focus" or api.iconic(hwnd):
        if not api.show(hwnd, 6 if minimize else 9):  # SW_MINIMIZE / SW_RESTORE
            raise RuntimeError("Windows refused the window change.")
        until = time.monotonic() + 1
        while bool(api.iconic(hwnd)) != minimize:
            if time.monotonic() >= until or api.pid(hwnd) != pid:
                raise RuntimeError("Windows did not confirm the window change.")
            time.sleep(0.02)
    if action == "focus" and (
        api.pid(hwnd) != pid or not api.activate(hwnd) or api.current() != hwnd
    ):
        raise RuntimeError("Windows did not grant foreground focus.")
    return f"{action} 0x{hwnd:X}"
