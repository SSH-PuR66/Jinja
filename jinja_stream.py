"""One Codex stdio server per turn. Only assistant deltas reach the renderer."""

import json
import os
import queue
import shutil
import subprocess as sp
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def command(route, model):
    return [
        shutil.which("pwsh.exe") or "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(ROOT / "jinja_route.ps1"),
        "-Route",
        route,
        "-Model",
        model,
    ]


def stop(proc):
    if proc.poll() is None:
        sp.run(
            [
                str(Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"),
                "/PID",
                str(proc.pid),
                "/T",
                "/F",
            ],
            capture_output=True,
            check=False,
        )


def stream(route, model, prompt, thread, extra, emit, failure):
    env = dict(os.environ, JINJA_CODEX_ARGS=json.dumps(extra))
    events = queue.Queue()
    diagnostics = bytearray()
    proc = sp.Popen(
        command(route, model) + ["-Stream"],
        cwd=ROOT,
        env=env,
        stdin=sp.PIPE,
        stdout=sp.PIPE,
        stderr=sp.PIPE,
    )

    def read_events():
        try:
            for line in proc.stdout:
                try:
                    data = json.loads(line)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    events.put(data)
        finally:
            events.put(None)

    def read_errors():
        for line in proc.stderr:
            if b"mcp" not in line.lower():
                diagnostics.extend(line)
                del diagnostics[:-16384]

    def send(data):
        proc.stdin.write(json.dumps(data, ensure_ascii=False).encode("utf8") + b"\n")
        proc.stdin.flush()

    readers = [
        threading.Thread(target=f, daemon=True) for f in (read_events, read_errors)
    ]
    for reader in readers:
        reader.start()
    pieces = {}
    deadline = time.monotonic() + 150
    try:
        send(
            {
                "id": 1,
                "method": "initialize",
                "params": {
                    "clientInfo": {
                        "name": "jinja",
                        "title": "Jinja",
                        "version": "1.0.0",
                    }
                },
            }
        )
        while True:
            try:
                ev = events.get(timeout=max(0, deadline - time.monotonic()))
            except queue.Empty:
                raise RuntimeError("Codex idle for 150 seconds. Try /retry.") from None
            if ev is None:
                return failure(b"", bytes(diagnostics), proc.poll() or 1, thread)
            method = ev.get("method")
            p = ev.get("params") or {}
            if method and "id" in ev:
                send(
                    {
                        "id": ev["id"],
                        "error": {
                            "code": -32601,
                            "message": "Interactive requests disabled",
                        },
                    }
                )
                continue
            if "error" in ev or (method == "error" and not p.get("willRetry")):
                error = ev.get("error") or p.get("error")
                return failure(b"", json.dumps(error).encode(), 1, thread)
            if ev.get("id") == 1:
                send({"method": "initialized", "params": {}})
                args = {
                    "cwd": str(ROOT),
                    "model": model,
                    "sandbox": "read-only",
                    "approvalPolicy": "never",
                }
                if thread:
                    args["threadId"] = thread
                send(
                    {
                        "id": 2,
                        "method": "thread/resume" if thread else "thread/start",
                        "params": args,
                    }
                )
            elif ev.get("id") == 2:
                result = ev["result"]
                thread = result["thread"]["id"]
                send(
                    {
                        "id": 3,
                        "method": "turn/start",
                        "params": {
                            "threadId": thread,
                            "model": model,
                            "input": [{"type": "text", "text": prompt}],
                        },
                    }
                )
            elif p.get("threadId") != thread:
                continue
            elif method == "item/agentMessage/delta":
                key = p["itemId"]
                pieces[key] = pieces.get(key, "") + p["delta"]
                emit("\n\n".join(pieces.values()))
                deadline = time.monotonic() + 150
            elif method == "item/completed" and p["item"]["type"] == "agentMessage":
                item = p["item"]
                pieces[item["id"]] = item["text"]
            elif method == "turn/completed":
                turn = p["turn"]
                if turn["status"] != "completed" or not any(pieces.values()):
                    return failure(
                        b"", json.dumps(turn.get("error")).encode(), 1, thread
                    )
                return thread, "\n\n".join(pieces.values())
    finally:
        try:
            proc.stdin.close()
            proc.wait(timeout=2)
        except (BrokenPipeError, sp.TimeoutExpired):
            stop(proc)
        for reader in readers:
            reader.join(1)
        proc.stdout.close()
        proc.stderr.close()
