"""Ephemeral tasks, isolated DAG plans and atomic output publication."""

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
    # The worker route sets memory-off flags itself. Never inherit chat overrides.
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


def publish(output):
    plugins = ROOT / "plugins"
    plugins.mkdir(exist_ok=True)
    if plugins.resolve() != plugins:
        raise RuntimeError("Unexpected plugins directory link.")
    dest = plugins / ("dag_" + uuid.uuid4().hex[:12])
    with tempfile.TemporaryDirectory(dir=plugins) as stage:
        bundle = shutil.copytree(output, Path(stage) / "bundle")
        bundle.rename(dest)
    return dest


def packer_home():
    location = os.getenv("DAG_PACKER_HOME")
    home = Path(location).expanduser() if location else ROOT.parent / "dag-packer"
    if not all(
        (home / name).is_file()
        for name in (".venv/Scripts/python.exe", "normalizer.py", "dispatch.py")
    ):
        raise RuntimeError(
            "Set DAG_PACKER_HOME to a dag-packer checkout with its venv."
        )
    return home.resolve()


def accepted(report, name):
    """Require the disposable-home dispatcher's complete verification evidence."""
    codex = report["codex"]
    settings = codex["settings"]
    memory = settings["memories"]
    return (
        report["bundle"] == name
        and report["status"] == "accepted"
        and report["cleaned"] is True
        and report["violations"] == []
        and report["before"]["exit"] == 1
        and report["worker"]["exit"] == report["after"]["exit"] == 0
        and {"--strict-config", "--ephemeral"} <= set(codex["flags"])
        and not any(
            key.startswith(("memories.", "features.memories"))
            for key in codex["dropped"]
        )
        and settings["features"]["memories"] is False
        and memory["use_memories"] is False
        and memory["generate_memories"] is False
        and memory["dual_write"] is False
        and memory["disable_on_external_context"] is True
    )


def run_plan(spec, folder, model):
    """Delegate to dag-packer. Keep only accepted handlers and their coordinator map."""
    home = packer_home()
    python = home / ".venv/Scripts/python.exe"
    source = folder / "plan.json"
    aliases = folder / "alias_map.json"
    workers = folder / "workers"
    source.write_text(spec, encoding="utf-8")

    def invoke(script, *args):
        result = sp.run(
            [python, "-B", home / script, *args],
            cwd=home,
            stdin=sp.DEVNULL,
            capture_output=True,
            check=False,
        )
        if result.returncode:
            raise RuntimeError(
                f"{script} exited {result.returncode}. Nothing installed."
            )
        return result.stdout

    # The exported alias map is sorted alphabetically. Only the compiled plan
    # retains the dependency order, and DTO names differ from numbered slots.
    build = ("normalizer.py", source, "--alias-map", aliases, "--alias-style", "dto")
    try:
        order = json.loads(invoke(*build))["order"]
        invoke(*build, "--export-bundles", workers)
        if (
            not isinstance(order, list)
            or not order
            or any(not re.fullmatch(r"[a-z][a-z0-9_]*", name) for name in order)
            or len(order) != len(set(order))
            or set(order) != {p.name for p in workers.iterdir()}
        ):
            raise ValueError
        reports = invoke(
            "dispatch.py",
            *(workers / name for name in order),
            "--auth-home",
            Path.home() / ".codex-desktop",
            "--model",
            model,
        ).splitlines()
        if len(reports) != len(order) or not all(
            accepted(json.loads(line), name) for line, name in zip(reports, order)
        ):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError):
        raise RuntimeError(
            "Invalid or incomplete dag-packer result. Nothing installed."
        ) from None

    out = folder / "output"
    out.mkdir()
    shutil.copyfile(aliases, out / aliases.name)
    for name in order:
        shutil.copyfile(workers / name / "worker.py", out / f"{name}.py")
    dest = publish(out)
    return (
        f"dispatch.py exit 0 · {len(order)} workers accepted · {dest} (not auto-loaded)"
    )


def run(spec, model):
    spec = spec.strip()
    if not spec:
        raise RuntimeError("Use /dag a task or /dag path-to-spec.txt")
    path = Path(spec.strip('"'))
    json_file = False
    inline = spec.startswith("{")
    if (
        not inline
        and (len(spec) < 250 or path.suffix.lower() == ".json")
        and path.is_file()
    ):
        if (
            path.suffix.lower() not in (".txt", ".md", ".json")
            or path.stat().st_size > 128000
        ):
            raise RuntimeError("Use a text, Markdown or JSON spec up to 128 KB.")
        spec = path.read_text(encoding="utf-8-sig")
        json_file = path.suffix.lower() == ".json"
    elif (
        not inline
        and path.suffix.lower() == ".json"
        and (spec.startswith('"') or not any(c.isspace() for c in spec))
    ):
        raise RuntimeError("JSON spec file not found.")
    plan = False
    if json_file or inline:
        if len(spec.encode("utf-8")) > 128000:
            raise RuntimeError("Use a JSON spec up to 128 KB.")
        try:
            data = json.loads(spec)
        except ValueError:
            if json_file or '"tasks"' in spec:
                raise RuntimeError("Invalid JSON spec.") from None
        else:
            plan = (
                isinstance(data, dict)
                and "tasks" in data
                and ("fields" in data or "integration_tests" in data)
            )
    if re.search(
        r'(?i)sk-[\w-]{12,}|(?:api[_-]?key|authorization|cookie|password|secret)"?\s*[:=]',
        spec,
    ):
        raise RuntimeError("Remove credentials from the worker spec.")
    with tempfile.TemporaryDirectory(prefix="jinja-") as tmp:
        folder = Path(tmp)
        if plan:
            return run_plan(spec, folder, model)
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
        dest = publish(out)
        return f"Worker exit 0 · verify.py exit 0 · {len(files)} files in {dest} (not auto-loaded)"
