"""Single ephemeral worker, independent validation and atomic output publication."""

import json
import os
import re
import shutil
import subprocess as sp
import sys
import tempfile
import uuid
from pathlib import Path

from jinja_stream import ROOT, command, stop


def generate(spec, folder, model):
    task = (
        "Return only JSON mapping plain filenames to their complete UTF-8 text contents. "
        "Allowed extensions: .py .json .md .txt. No folders. Do not run tools or write files. "
        "Deliver the requested artifact, not instructions. Task:\n" + spec
    )
    env = dict(os.environ)
    env.pop("JINJA_CODEX_ARGS", None)
    with sp.Popen(
        command("chatgpt", model) + ["-Worker"],
        cwd=folder,
        env=env,
        stdin=sp.PIPE,
        stdout=sp.PIPE,
        stderr=sp.DEVNULL,
    ) as p:
        try:
            out, _ = p.communicate(task.encode("utf8"), timeout=180)
        except (KeyboardInterrupt, sp.TimeoutExpired) as exc:
            stop(p)
            if isinstance(exc, KeyboardInterrupt):
                raise
            raise RuntimeError("Worker timed out.") from None
        if p.returncode:
            raise RuntimeError(f"Worker exited {p.returncode}. Nothing installed.")
    answer = None
    done = False
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if (
            event.get("type") == "item.completed"
            and event["item"]["type"] == "agent_message"
        ):
            answer = event["item"]["text"]
        if event.get("type") == "turn.completed":
            done = True
    if not answer or not done:
        raise RuntimeError("Worker did not complete.")
    return answer


def run(spec, model):
    spec = spec.strip()
    if not spec:
        raise RuntimeError("Use /dag a task or /dag path-to-spec.txt")
    path = Path(spec.strip('"'))
    if len(spec) < 250 and path.is_file():
        if (
            path.suffix.lower() not in (".txt", ".md", ".json")
            or path.stat().st_size > 128000
        ):
            raise RuntimeError("Use a text, Markdown or JSON spec up to 128 KB.")
        spec = path.read_text(encoding="utf-8-sig")
    if re.search(
        r"(?i)sk-[\w-]{12,}|(?:api[_-]?key|authorization|cookie|password|secret)\s*[:=]",
        spec,
    ):
        raise RuntimeError("Remove credentials from the worker spec.")
    with tempfile.TemporaryDirectory(prefix="jinja-") as tmp:
        folder = Path(tmp)
        answer = generate(spec, folder, model)
        out = folder / "output"
        out.mkdir()
        try:
            files = json.loads(answer)
            if not isinstance(files, dict) or not 1 <= len(files) <= 16:
                raise ValueError
            for name, body in files.items():
                if (
                    not re.fullmatch(
                        r"[a-zA-Z_][a-zA-Z0-9_-]{0,62}\.(py|txt|md|json)", name
                    )
                    or not isinstance(body, str)
                    or len(body) > 512000
                    or os.path.isreserved(name)
                ):
                    raise ValueError
                with (out / name).open("x", encoding="utf8") as f:
                    f.write(body)
        except (ValueError, TypeError, OSError):
            raise RuntimeError(
                "Worker returned an invalid bundle. Nothing installed."
            ) from None
        shutil.copyfile(ROOT / "verify.py", folder / "verify.py")
        checked = sp.run(
            [sys.executable, "-I", "-S", "verify.py"],
            cwd=folder,
            capture_output=True,
            check=False,
            timeout=15,
        )
        if checked.returncode:
            raise RuntimeError(
                f"verify.py exited {checked.returncode}. Nothing installed."
            )
        plugins = ROOT / "plugins"
        plugins.mkdir(exist_ok=True)
        if plugins.resolve() != plugins:
            raise RuntimeError("Unexpected plugins directory link.")
        dest = plugins / ("dag_" + uuid.uuid4().hex[:12])
        with tempfile.TemporaryDirectory(dir=plugins) as stage:
            bundle = shutil.copytree(out, Path(stage) / "bundle")
            Path(bundle).rename(dest)
        return f"Worker exit 0 · verify.py exit 0 · {len(files)} files in {dest} (not auto-loaded)"
