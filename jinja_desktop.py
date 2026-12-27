"""Local JSON-lines adapter for Jinja Desktop. No web server or shell-command API."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import forge
import jinja_chat as chat
import jinja_proxy as proxy
import jinja_runtime as runtime


ROOT = Path(__file__).resolve().parent
LANES = ("astra", "alt", "chatgpt", "grants")
MAX_FRAME = 512 * 1024
MAX_TEXT = 64 * 1024
MAX_ANSWER = 256 * 1024
MAX_HISTORY = 1024 * 1024
REQUEST_ID = re.compile(r"[a-zA-Z0-9_.:-]{1,96}")
SECRET = re.compile(
    r"(?i)\b(?:sk-[a-z0-9_-]+|gh[pousr]_\w+|github_pat_\w+|eyJ[\w.-]{8,}|bearer\s+\S+)"
)
PRIVATE_LINE = re.compile(
    r"""(?im)^.*(?:authorization|api[_-]?key|cookie|password|passwd|token|secret|credentials?)"""
    r"""["']?\s*[:=].*$"""
)


class Notice(Exception):
    """Only messages constructed here can reach the UI."""


def visible(text):
    return SECRET.sub("[redacted]", PRIVATE_LINE.sub("[redacted]", chat.clean(text)))


def model_name(value):
    if (isinstance(value, str) and re.fullmatch(r"[\w][\w./:-]{0,199}", value, re.ASCII)
            and "://" not in value and visible(value) == value):
        return value
    return "Unavailable"


def account_ok(name):
    try:
        chat.verify_route(name)
        return True
    except (RuntimeError, ValueError, OSError, AttributeError, TypeError):
        return False


def installed():
    try:
        home = runtime.proxy_home()
        return all((home / name).is_file() for name in
                   (".venv/Scripts/python.exe", "config.local.yaml", "sse_dev_proxy/__main__.py"))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def choose_workspace(current):
    # The native dialog is the only source of paths. Web content cannot name a path.
    from tkinter import Tk, filedialog

    root = Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
        path = filedialog.askdirectory(parent=root, initialdir=str(current), mustexist=True,
                                       title="Select a Jinja workspace")
        if not path:
            return None
        picked = Path(path).resolve(strict=True)
        if not picked.is_dir():
            raise Notice("Choose an existing folder.")
        return picked
    finally:
        root.destroy()


def open_terminal(workspace):
    launcher = ROOT / "jinja.cmd"
    if os.name != "nt" or not launcher.is_file():
        raise Notice("The Jinja Windows launcher is unavailable.")
    cmd = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
    mode = " up" if runtime.local_status(runtime.LEGACY).ok else ""
    # Only fixed, locally installed commands. Never interpolate the selected workspace
    # or any message into the command line. Disable cmd startup scripts and delayed expansion.
    subprocess.Popen(
        f'"{cmd}" /d /v:off /s /c ""%JINJA_DESKTOP_CLI%"{mode}"',
        executable=str(cmd), cwd=workspace, env=dict(os.environ, JINJA_DESKTOP_CLI=str(launcher)),
        creationflags=subprocess.CREATE_NEW_CONSOLE,
    )


def offline_demo():
    """Exercise Forge's fixed example in its own working folder and journal."""
    started = time.monotonic()
    failure = "The isolated Forge demo could not be verified and rolled back."
    try:
        with tempfile.TemporaryDirectory(prefix="jinja-demo-") as folder:
            root = Path(folder).resolve()
            work = root / "work"
            work.mkdir()
            output = work / "forge-result.json"
            env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
            env.update(dict.fromkeys(("LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOME",
                                      "TMPDIR", "TMP", "TEMP"), str(root)))
            # Invoke the installed CLI directly. Neither the selected workspace nor
            # any WebView fields can select a plan, engine, path or command.
            for action in ("demo", "verify", "rollback"):
                remaining = 20 - (time.monotonic() - started)
                if remaining <= 0:
                    raise Notice("The isolated Forge demo timed out.")
                process = subprocess.run(
                    [sys.executable, "-I", "-B", "-S", "-X", "utf8", str(Path(forge.__file__).resolve()), action],
                    cwd=work, env=env, timeout=remaining, check=True,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                receipt = json.loads(process.stdout)
                rollback = action == "rollback"
                phase = "rolled_back" if rollback else "verified"
                if (receipt["engine"] != "offline" or receipt["stages"] != 3 or receipt["phase"] != phase
                        or output.is_symlink() or (output.exists() if rollback else not output.is_file())):
                    raise Notice(failure)
    except subprocess.TimeoutExpired:
        raise Notice("The isolated Forge demo timed out.") from None
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        raise Notice(failure) from None
    return {"stages": 3, "verified": True, "rolled_back": True,
            "elapsed_ms": round((time.monotonic() - started) * 1000)}


def lane_rows(info, detailed):
    # The detailed route API can warm command credentials. Stay on the local summary
    # whenever a route is explicitly marked unchecked, even on a manual refresh.
    details = {}
    if detailed and info.ok and all(row["status"] != "unchecked" for row in info.rows("astra_pool")):
        try:
            details = proxy.health(timeout=3)["lanes"]
        except (OSError, RuntimeError, TypeError, KeyError, ValueError):
            pass
    lanes = {}
    for lane in ("astra", "alt"):
        key = chat.LANES[lane]
        extra = details.get(key, []) if isinstance(details, dict) else []
        rows = []
        for pos, source in enumerate(info.rows(key)):
            row = {"model": model_name(source["model"]), "status": source["status"]}
            if row["status"] == "cooldown" and isinstance(extra, list) and pos < len(extra):
                item = extra[pos]
                if (isinstance(item, dict) and item.get("model") == source["model"]
                        and item.get("status") == "cooldown"):
                    seconds, until = item.get("cooldown_seconds"), item.get("cooldown_until")
                    if type(seconds) is int and seconds >= 0:
                        row["cooldown_seconds"] = seconds
                    if isinstance(until, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", until):
                        row["cooldown_until"] = until
            rows.append(row)
        lanes[lane] = rows
    return lanes


@dataclass
class Conversation:
    history: list = field(default_factory=list)
    thread: str | None = None
    turns: int = 0


@dataclass
class Turn:
    id: str
    lane: str
    prompt: str
    effort: str
    session: Conversation
    last_update: float | None = None


class Bridge:
    def __init__(self, send, workspace=None):
        self.send = send
        self.workspace = workspace or Path.cwd()
        self.sessions = {lane: Conversation() for lane in LANES}
        self.pending = {}
        self.lock = threading.RLock()
        self.slots = threading.BoundedSemaphore(len(LANES))

    def status(self, action):
        started = canceled = False
        if action == "workspace":
            picked = choose_workspace(self.workspace)
            canceled = picked is None
            if picked:
                self.workspace = picked
        if action == "start":
            try:
                info, started = runtime.ensure_primary()
            except (OSError, RuntimeError, ValueError):
                raise Notice("SSE could not start. Check the local installation and port 8787.") from None
        else:
            info = runtime.local_status(runtime.LEGACY)
        data = info.data if info.ok else {}
        middleware = data.get("middleware", {})
        return {
            "online": info.ok, "endpoint": runtime.LEGACY.removeprefix("http://"),
            "latency_ms": info.latency_ms, "problem": visible(info.problem),
            "started": started, "proxy_available": installed(), "canceled": canceled,
            "workspace": visible(str(self.workspace)),
            "accounts": {lane: account_ok(lane) for lane in ("chatgpt", "grants")},
            "middleware": {k: middleware.get(k) is True for k in ("enabled", "response_retry")},
            "lanes": lane_rows(info, action == "routes"),
            "policy_ok": data.get("header_policy_ok") is True,
            "stateless": data.get("stateless") is True,
            "worker_isolation": data.get("worker_isolation") is True,
            "no_downgrade": data.get("no_downgrade") is True,
            "build_id": runtime.BUILD if info.ok else "",
        }

    def doctor(self):
        report = json.loads(forge.command(self.workspace, "doctor"))
        checks = {k: report.get(k) is True for k in ("powershell", "codex", "wsl", "dag")}
        return {**checks, "version": forge.VERSION, "python": sys.version.split()[0],
                "proxy": runtime.local_status(runtime.LEGACY).ok,
                "packages": {k: report["packages"].get(k) is True for k in ("rich", "yaml", "prompt_toolkit")}}

    def reply(self, ident, result=None, error=None):
        with self.lock:
            if error:
                self.send({"id": ident, "ok": False, "error": error})
            else:
                self.send({"id": ident, "ok": True, "result": result})

    def dispatch(self, request):
        ident = request.get("id") if isinstance(request, dict) else None
        if not isinstance(ident, str) or not REQUEST_ID.fullmatch(ident) or visible(ident) != ident:
            return self.reply("", error="Invalid request identifier.")
        try:
            action = request.get("action")
            if action in ("status", "start", "routes", "workspace"):
                result = self.status(action)
            elif action == "doctor":
                result = self.doctor()
            elif action == "forge_demo":
                if set(request) != {"id", "action"}:
                    raise Notice("The offline demo takes no arguments.")
                result = offline_demo()
            elif action == "terminal":
                open_terminal(self.workspace)
                result = {"opened": True}
            elif action in ("chat", "stop", "clear"):
                lane = request.get("lane")
                if lane not in LANES:
                    raise Notice("Select a valid chat tab.")
                if action == "chat":
                    return self.begin(ident, lane, request.get("text"), request.get("effort", "medium"))
                with self.lock:
                    turn = self.pending.pop(lane, None)
                    if turn:
                        self.reply(turn.id, error="Response stopped.")
                    result = {"lane": lane, "stopped": turn is not None}
                    if action == "clear":
                        self.sessions[lane] = Conversation()
                        result["turns"] = 0
            else:
                raise Notice("Unknown desktop action.")
        except Notice as exc:
            return self.reply(ident, error=str(exc))
        except Exception:
            return self.reply(ident, error="Jinja could not complete this local action.")
        self.reply(ident, result)

    def begin(self, ident, lane, text, effort):
        if not isinstance(text, str) or not text.strip() or "\0" in text:
            raise Notice("Enter a message.")
        if len(text.encode("utf8")) > MAX_TEXT:
            raise Notice("This message is too long. Send a shorter message.")
        if effort not in ("low", "medium", "high"):
            raise Notice("Choose low, medium or high effort.")
        with self.lock:
            if lane in self.pending:
                raise Notice("A response is already in progress on this tab.")
            if any(turn.id == ident for turn in self.pending.values()):
                raise Notice("This request is already in progress.")
            if not self.slots.acquire(blocking=False):
                raise Notice("Previous responses are still closing. Try again shortly.")
            session = self.sessions[lane]
            turn = Turn(ident, lane, text, effort, Conversation(session.history.copy(), session.thread, session.turns))
            # A failed or canceled native resume cannot be retried against a partially advanced thread.
            session.thread = None
            self.pending[lane] = turn
            try:
                threading.Thread(target=self.respond, args=(turn,), daemon=True).start()
            except Exception:
                self.pending.pop(lane)
                session.thread = turn.session.thread
                self.slots.release()
                raise

    def preview(self, turn, text):
        with self.lock:
            if self.pending.get(turn.lane) is not turn:
                raise Notice("Response stopped.")
            if len(text.encode("utf8")) > MAX_ANSWER:
                raise Notice("The answer exceeded the desktop limit. Request a shorter answer.")
            now = time.monotonic()
            if not text or turn.last_update is None or now - turn.last_update >= .045:
                self.send({"id": turn.id, "event": "delta", "text": visible(text)})
                turn.last_update = now if text else None

    def answer(self, turn):
        lane, session = turn.lane, turn.session
        if lane != "chatgpt":
            info = runtime.local_status(runtime.LEGACY)
            if not info.ok:
                raise Notice("SSE is unavailable on port 8787. Check the local service.")
            if lane in chat.LANES and not any(
                row["status"] in ("ready", "unchecked") for row in info.rows(chat.LANES[lane])
            ):
                raise Notice("No route is ready on this tab. Refresh the route list for availability.")
        with self.lock:
            if self.pending.get(lane) is not turn:
                raise Notice("Response stopped.")

        def emit(text):
            self.preview(turn, text)

        served = lane
        if lane in chat.LANES:
            prior_bytes = sum(len(row["content"].encode("utf8")) for row in session.history)
            if prior_bytes + len(turn.prompt.encode("utf8")) > MAX_HISTORY:
                raise Notice("Conversation full. Start a new chat on this tab.")
            state = {"history": session.history.copy(), "effort": turn.effort}
            text, route = chat.ask_lane(turn.prompt, state, chat.LANES[lane], emit, routing="strict")
            served = {"astra_pool": "astra", "alt_pool": "alt"}[route["lane"]]
            model = route.get("model") or ("gpt-6.3-astra" if served == "astra" else "Alt")
            # A configured provider preflight may redirect a request. Do not merge tab histories.
            if served == lane:
                session.history = state["history"]
        else:
            if not account_ok(lane):
                raise Notice("This account's routing could not be verified.")
            model = chat.DEFAULTS[lane]
            session.thread, text = chat.ask(turn.prompt, session.thread, lane, model, emit, effort=turn.effort)
        if not text or len(text.encode("utf8")) > MAX_ANSWER:
            raise Notice("No displayable answer was returned. Try a shorter request.")
        session.turns += 1
        return {"lane": lane, "served_lane": served, "model": model_name(model),
                "text": visible(text), "turns": session.turns}

    def respond(self, turn):
        error = result = None
        try:
            result = self.answer(turn)
        except Notice as exc:
            error = str(exc)
        except Exception:
            # Never send transport bodies, local account details or tracebacks through the WebView.
            error = "Chat could not finish. Check the selected route and account availability."
        finally:
            with self.lock:
                self.slots.release()
                if self.pending.get(turn.lane) is turn:
                    del self.pending[turn.lane]
                    if result is not None:
                        self.sessions[turn.lane] = turn.session
                    self.reply(turn.id, result, error)


def run(reader, writer):
    def send(frame):
        writer.write(json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode("utf8") + b"\n")
        writer.flush()

    bridge = Bridge(send)
    while line := reader.readline(MAX_FRAME + 1):
        if len(line) > MAX_FRAME:
            while line and not line.endswith(b"\n"):
                line = reader.readline(MAX_FRAME + 1)
            bridge.reply("", error="Desktop request is too large.")
            continue
        try:
            request = json.loads(line)
        except (ValueError, RecursionError):
            bridge.reply("", error="Invalid desktop request.")
            continue
        bridge.dispatch(request)
    with bridge.lock:
        bridge.pending.clear()


if __name__ == "__main__":
    if sys.argv[1:] != ["--bridge"]:
        raise SystemExit("Start Jinja Desktop through the installed application.")
    proxy.pin_primary()
    run(sys.stdin.buffer, sys.stdout.buffer)
