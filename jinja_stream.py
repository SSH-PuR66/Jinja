"""One Codex stdio server per turn. Answers and public summaries stay separate."""

import json
import os
import queue
import shutil
import subprocess as sp
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class Summary:
    """Collect published summary parts in arrival order for a single turn."""

    def __init__(self, emit):
        self.emit = emit
        self.parts = {}

    def append(self, item, index, delta, *, snapshot=False):
        if self.emit is None or not isinstance(delta, str) or not delta:
            return
        if not isinstance(item, str) or not isinstance(index, int):
            return
        key = (item, index)
        if snapshot:
            old = self.parts.get(key, "")
            if not delta.startswith(old) or delta == old:
                return
            delta = delta[len(old):]
        self.parts[key] = self.parts.get(key, "") + delta
        self.emit("\n\n".join(self.parts.values()))

    def reset(self):
        self.parts.clear()
        if self.emit is not None:
            self.emit("")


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
            creationflags=getattr(sp, "CREATE_NO_WINDOW", 0),
        )


def stream(route, model, prompt, thread, extra, emit, failure, *, on_summary=None, workspace=None, record=None, effort="medium"):
    env = dict(os.environ, JINJA_CODEX_ARGS=json.dumps(extra))
    if workspace is not None:
        if route != "chatgpt" or thread or not workspace.is_absolute() or not workspace.is_dir():
            raise RuntimeError("A write task requires a fresh Desktop turn in an existing local folder.")
        # Don't inherit other providers' credentials, private sessions or chat overrides.
        keep = {"APPDATA", "COMPUTERNAME", "COMSPEC", "HOME", "HOMEDRIVE", "HOMEPATH",
                "LOCALAPPDATA", "NUMBER_OF_PROCESSORS", "OS", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE",
                "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PSMODULEPATH",
                "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "USERDOMAIN", "USERNAME", "USERPROFILE", "WINDIR"}
        env = {k: v for k, v in env.items() if k.upper() in keep}
    events = queue.Queue()
    diagnostics = bytearray()
    proc = sp.Popen(
        command(route, model) + ["-Stream", "-Effort", effort] + (["-Workspace"] if workspace else []),
        cwd=workspace or ROOT,
        env=env,
        creationflags=getattr(sp, "CREATE_NO_WINDOW", 0),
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
    starts = {}
    summary = Summary(on_summary)
    turn_id = None
    idle = 86400 if effort == "persistent" else 150
    deadline = time.monotonic() + idle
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
                    "cwd": str(workspace or ROOT),
                    "model": model,
                    "sandbox": "read-only",
                    "approvalPolicy": "never",
                }
                if workspace is not None:
                    args.update(sandbox="workspace-write", ephemeral=True)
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
                if result.get("model", model) != model:
                    raise RuntimeError("Codex selected a different model. Turn stopped.")
                thread = result["thread"]["id"]
                send(
                    {
                        "id": 3,
                        "method": "turn/start",
                        "params": {
                            "threadId": thread,
                            "effort": effort,
                            "model": model,
                            "input": [{"type": "text", "text": prompt}],
                            **({"cwd": str(workspace), "sandboxPolicy": {
                                "type": "workspaceWrite", "writableRoots": [str(workspace)],
                                "networkAccess": False, "excludeTmpdirEnvVar": True,
                                "excludeSlashTmp": True,
                            }} if workspace is not None else {}),
                            **({"summary": "detailed"} if on_summary is not None else {}),
                        },
                    }
                )
            elif ev.get("id") == 3:
                turn_id = (ev.get("result") or {}).get("turn", {}).get("id")
            elif (
                thread is None
                or p.get("threadId") != thread
                or (turn_id and p.get("turnId", turn_id) != turn_id)
            ):
                continue
            if method and method.startswith("item/"):
                deadline = time.monotonic() + idle
            if method == "item/started" and record:
                starts[p["item"]["id"]] = time.monotonic()
            if method == "item/completed" and record:
                item = p.get("item", {})
                if item.get("type") in ("commandExecution", "fileChange", "collabAgentToolCall", "mcpToolCall"):
                    duration = item.get("durationMs")
                    began = starts.pop(item.get("id"), None)
                    if duration is None and began is not None:
                        duration = round(1000 * (time.monotonic() - began))
                    record(item["type"], item.get("exitCode"), duration)
            if method == "item/reasoning/summaryTextDelta":
                summary.append(
                    p.get("itemId", ""), p.get("summaryIndex", 0), p.get("delta")
                )
                deadline = time.monotonic() + idle
            elif method == "item/agentMessage/delta":
                key = p["itemId"]
                pieces[key] = pieces.get(key, "") + p["delta"]
                emit("\n\n".join(pieces.values()))
                deadline = time.monotonic() + idle
            elif method == "item/completed" and p["item"]["type"] == "reasoning":
                item = p["item"]
                if isinstance(item.get("summary"), list):
                    for index, text in enumerate(item["summary"]):
                        summary.append(item.get("id", ""), index, text, snapshot=True)
            elif method == "item/completed" and p["item"]["type"] == "agentMessage":
                item = p["item"]
                pieces[item["id"]] = item["text"]
            elif method == "turn/completed":
                turn = p["turn"]
                if turn["status"] != "completed" or turn.get("error") or not any(pieces.values()):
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
