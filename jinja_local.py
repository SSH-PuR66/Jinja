"""Explicit, local commands. Chat output never enters this dispatcher."""

import os
import re
import shlex
import subprocess as sp
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def bridge(name, tail, emit):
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
