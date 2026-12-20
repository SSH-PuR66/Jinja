"""Ephemeral tasks, isolated DAG plans and atomic output publication."""

import hashlib
import json
import os
import re
import shutil
import subprocess as sp
import sys
import tempfile
import uuid
from pathlib import Path

import jinja_proxy
from jinja_effort import LEVELS
from jinja_stream import ROOT, command, stop

LANES = {"astra": "astra_pool", "alt": "alt_pool"}


def options(tail):
    effort = lane = None
    while match := re.match(r"\s*--(lane|effort)(?:\s+|=)(\S+)\s*(.*)", tail, re.S):
        if match[1] == "lane":
            lane, tail = split_lane(tail)
        else:
            effort, tail = match[2], match[3]
            if effort not in LEVELS:
                raise RuntimeError("Use --effort " + ", ".join(LEVELS))
    return lane, effort, tail


def split_lane(tail):
    """'--lane alt write a parser' -> ('alt', 'write a parser'). No flag -> (None, tail)."""
    match = re.match(r"\s*--lane(?:\s+|=)(\S+)\s*(.*)", tail, re.DOTALL)
    if not match:
        return None, tail
    lane = match[1].lower()
    if lane not in (*LANES, "auto"):
        raise RuntimeError("Use --lane astra, --lane alt or --lane auto.")
    return lane, match[2]


def task_text(spec):
    return (
        "Return only JSON mapping plain filenames to their complete UTF-8 text contents. "
        "Allowed extensions: .py .json .md .txt. No folders. Do not run tools or write files. "
        "Deliver the requested artifact, not instructions. Task:\n" + spec
    )


def generate_lane(spec, lane, effort=None):
    """A plain completion through the proxy: no tools, no files. Returns (answer, served by)."""
    messages = [{"role": "user", "content": task_text(spec)}]

    def call(name):
        mode = "auto" if lane == "auto" and name == "astra" else "strict"
        return jinja_proxy.stream(LANES[name], messages, lambda _: None, None, routing=mode, worker=True, effort=effort or ("medium" if name == "astra" else None))

    try:
        answer, info = call("astra" if lane == "auto" else lane)
    except jinja_proxy.ProxyError as exc:
        if lane != "auto" or exc.code != "astra_pool_exhausted":
            raise
        answer, info = call("alt")
    if info["note"]:
        raise RuntimeError(f"Worker {info['note']}. Nothing installed.")
    answer = jinja_proxy.MARKER.sub("", answer)
    fenced = re.fullmatch(r"\s*```(?:json)?\s*\n(.*?)\n\s*```\s*", answer, re.DOTALL)
    return (fenced[1] if fenced else answer), f"{info['lane']}/{info['route']}"


def generate(spec, folder, model, effort=None):
    with tempfile.TemporaryDirectory(prefix="jinja-worker-", dir=os.getenv("LOCALAPPDATA")) as home:
        def check_home():
            for name in ("memories", "memories_v2", "AGENTS.md", "AGENTS.override.md", "config.toml"):
                if os.path.lexists(Path(home) / name):
                    raise RuntimeError("Worker home changed")
        check_home()
        try:
            return _generate(spec, folder, model, effort, home)
        finally:
            check_home()


def _generate(spec, folder, model, effort, home):
    task = task_text(spec)
    env = dict(os.environ, JINJA_WORKER_HOME=home, CODEX_HOME=home)
    # The worker route sets memory-off flags itself. Never inherit chat overrides.
    env.pop("JINJA_CODEX_ARGS", None)
    with sp.Popen(
        command("chatgpt", model) + ["-Worker"] + (["-Effort", effort] if effort else []),
        cwd=folder,
        env=env,
        stdin=sp.PIPE,
        stdout=sp.PIPE,
        stderr=sp.DEVNULL,
    ) as p:
        try:
            out, _ = p.communicate(task.encode("utf8"), timeout=86400 if effort == "persistent" else 180)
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
    from jinja_runtime import component
    home = component("DAG_PACKER_HOME", "dag-packer")
    if not all(
        (home / name).is_file()
        for name in (".venv/Scripts/python.exe", "normalizer.py", "dispatch.py")
    ):
        raise RuntimeError(
            "Set DAG_PACKER_HOME to a dag-packer checkout with its venv."
        )
    return home.resolve()


def accepted(report, name, lane=None):
    """Common promotion checks plus backend-specific proof of isolation."""
    if not (
        report["bundle"] == name
        and report["status"] == "accepted"
        and report["cleaned"] is True
        and report["violations"] == []
        and report["before"]["exit"] == 1
        and report["worker"]["exit"] == report["after"]["exit"] == 0
    ):
        return False
    if lane:
        proxy = report["proxy"]
        allowed = set(LANES.values()) if lane == "auto" else {LANES[lane]}
        return (
            proxy["requested"] == lane and proxy["lane"] in allowed
            and proxy["stateless"] is True and proxy["verifier"] == "bubblewrap"
        )
    codex = report["codex"]
    settings = codex["settings"]
    memory = settings["memories"]
    return (
        {"--strict-config", "--ephemeral"} <= set(codex["flags"])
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


def scaffold(data):
    """Turn a sequence of observed input/intermediate/expected values into single-output stages."""
    if not isinstance(data, dict) or "steps" not in data:
        return data
    steps, cases = data.get("steps"), data.get("cases")
    if (set(data) - {"steps", "cases", "goal", "stage_routes"} or not isinstance(steps, list)
            or not 1 <= len(steps) <= 32 or not isinstance(cases, list) or not 2 <= len(cases) <= 128):
        raise RuntimeError("Use 1–32 steps and at least two cases with an input and each expected stage output.")

    def kind(value):
        if type(value) is list and value and all(type(v) == type(value[0]) for v in value):
            return "array:" + kind(value[0])
        return {str: "string", int: "integer", bool: "boolean", float: "number"}[type(value)]

    names = ["source"] + [f"result_{i}" for i in range(1, len(steps)+1)]
    plan = {"goal": data.get("goal", "Resolve the supplied regression cases."),
            "constraints": ["One pure primitive per stage. No external I/O."],
            "inputs": names[:1], "fields": {}, "tasks": [],
            "integration_tests": ["Check the terminal result for every regression case."],
            "checks": [], "stage_routes": data.get("stage_routes", {})}
    try:
        if any(not isinstance(row, list) or len(row) != len(names) for row in cases):
            raise ValueError
        for index, name in enumerate(names):
            types = {kind(row[index]) for row in cases if row[index] != []}
            if len(types) != 1:
                raise ValueError
            plan["fields"][name] = {"kind": types.pop(), "meaning": f"Pipeline value {index}"}
        for i, step in enumerate(steps):
            if isinstance(step, str):
                step = {"work": step}
            if not isinstance(step, dict) or set(step) - {"id", "work", "effort"}:
                raise ValueError
            a, b = names[i:i+2]
            examples = []
            for row in cases:
                test = {"input": {a: row[i]}, "output": {b: row[i+1]}}
                if test not in examples:
                    examples.append(test)
            if len({json.dumps(t["input"]) for t in examples}) != len(examples) or len(examples) < 2:
                raise ValueError
            plan["tasks"].append({"id": step.get("id", f"stage_{i+1}"), "work": step["work"],
                                  "reads": [a], "writes": [b], "tests": examples,
                                  **({"effort": step["effort"]} if "effort" in step else {})})
        plan["checks"] = [{"input": {"source": row[0]}, "output": {names[-1]: row[-1]}} for row in cases]
    except (KeyError, ValueError, TypeError):
        raise RuntimeError("Each case needs consistent types and two distinct inputs per primitive.") from None
    return plan




def run_plan(spec, folder, model, lane=None, effort=None, *, publish_result=True):
    """Delegate to dag-packer. Keep only accepted handlers and their coordinator map."""
    home = packer_home()
    python = home / ".venv/Scripts/python.exe"
    source = folder / "plan.json"
    aliases = folder / "alias_map.json"
    workers = folder / "workers"
    plan = scaffold(json.loads(spec))
    checks = plan.pop("checks", [])
    if not isinstance(checks, list) or any(not isinstance(x, dict) or set(x) != {"input", "output"} for x in checks):
        raise RuntimeError("Each integration check needs input and output objects.")
    overrides = {}
    for task in plan.get("tasks", []):
        if not isinstance(task, dict):
            raise RuntimeError("Invalid primitive.")
        if "effort" in task:
            level = task.pop("effort")
            if level not in LEVELS:
                raise RuntimeError("Supported efforts: " + ", ".join(LEVELS))
            overrides[task.get("id")] = level
    stages = plan.pop("stage_routes", {})
    if not isinstance(stages, dict) or (lane != "auto" and any(not isinstance(v, dict) or "lane" in v for v in stages.values())):
        raise RuntimeError("stage_routes requires --lane auto and a map of stage names to lane and effort.")
    source.write_text(json.dumps(plan), encoding="utf-8")
    protected = [home / name for name in ("dispatch.py", "verify_worker.py", "normalizer.py", "glue.py")]
    protected += [Path(__file__), Path(__file__).with_name("jinja_route.ps1"), ROOT / "verify.py"]
    def fingerprint():
        return [hashlib.sha256(file.read_bytes()).digest() if file.exists() else None for file in protected]
    baseline = fingerprint()

    worker_port = None
    def invoke(script, *args):
        result = sp.run(
            [python, "-B", home / script, *args],
            cwd=home,
            **({"env": dict(os.environ, JINJA_WORKER_PORT=str(worker_port))} if worker_port else {}),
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
        mapping = json.loads(aliases.read_text(encoding="utf8")).get("tasks", {}).get("forward", {})
        stages = {mapping.get(k, k): v for k, v in stages.items()}
        overrides = {mapping.get(k, k): v for k, v in overrides.items()}
        if (set(stages) | set(overrides)) - set(order):
            raise ValueError
        groups = []
        expected = {}
        for name in order:
            opts = stages.get(name, {})
            if not isinstance(opts, dict) or set(opts) - {"lane", "effort"}:
                raise ValueError
            target = opts.get("lane", lane)
            level = opts.get("effort", overrides.get(name, effort))
            if lane and target not in (*LANES, "auto"):
                raise ValueError
            if level is not None and level not in LEVELS:
                raise RuntimeError("Supported efforts: " + ", ".join(LEVELS))
            if target == "alt" and level and level not in LEVELS[:3]:
                raise RuntimeError("Supported Alt efforts: low, medium, high")
            if target in ("astra", "auto") and not level:
                level = "medium"
            expected[name] = target
            if not groups or groups[-1][:2] != (target, level):
                groups.append((target, level, []))
            groups[-1][2].append(workers / name)
        reports = []
        for target, level, bundles in groups:
            backend = (["--lane", target] if target else
                       ["--auth-home", Path.home() / ".codex-desktop", "--model", model])
            if target:
                from urllib.parse import urlsplit
                endpoint = urlsplit(jinja_proxy.endpoint())
                if endpoint.hostname != "127.0.0.1" or not endpoint.port:
                    raise RuntimeError("DAG workers require a local proxy.")
                worker_port = endpoint.port
            rows = invoke("dispatch.py", *bundles, *backend, *(["--effort", level] if level else []),
                          *(["--timeout", "86400"] if level == "persistent" else []))
            if fingerprint() != baseline:
                raise RuntimeError("Worker verifier or launcher changed. Nothing installed.")
            batch = [json.loads(row) for row in rows.splitlines()]
            if len(batch) != len(bundles) or not all(
                accepted(row, bundle.name, expected[bundle.name]) for row, bundle in zip(batch, bundles)
            ):
                raise ValueError
            reports.extend(batch)
        if len(reports) != len(order):
            raise ValueError
        for case in checks:
            inputs = folder / "integration.json"
            inputs.write_text(json.dumps(case["input"]), encoding="utf8")
            output = invoke("glue.py", "--spec", source, "--alias-map", aliases,
                            "--handlers-dir", workers, "--isolated", "--input-json", inputs)
            if json.loads(output) != case["output"] or fingerprint() != baseline:
                raise RuntimeError("Local integration check failed. Nothing installed.")
    except (KeyError, TypeError, ValueError, AttributeError):
        raise RuntimeError(
            "Invalid or incomplete dag-packer result. Nothing installed."
        ) from None

    out = folder / "output"
    out.mkdir()
    shutil.copyfile(aliases, out / aliases.name)
    if checks:
        shutil.copyfile(source, out / "plan.json")
    for name in order:
        shutil.copyfile(workers / name / "worker.py", out / f"{name}.py")
    if not publish_result:
        return out
    dest = publish(out)
    via = " · " + ", ".join(row["proxy"]["lane"] for row in reports) if lane else ""
    return (
        f"dispatch.py exit 0 · {len(checks)} glue checks · {len(order)} workers accepted{via} · {dest} (not auto-loaded)"
    )


def run(spec, model, lane=None, *, workspace=None, effort=None):
    spec = spec.strip()
    if not spec:
        raise RuntimeError("Use /dag a task or /dag path-to-spec.txt")
    path = (workspace or Path.cwd()) / spec.strip('"')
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
        _, spec = Toolkit(path.parent).edit_source(str(path))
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
                and ("steps" in data or ("tasks" in data and ("fields" in data or "integration_tests" in data)))
            )
    if re.search(
        r'(?i)sk-[\w-]{12,}|(?:api[_-]?key|authorization|cookie|password|secret)"?\s*[:=]',
        spec,
    ):
        raise RuntimeError("Remove credentials from the worker spec.")
    with tempfile.TemporaryDirectory(prefix="jinja-") as tmp:
        folder = Path(tmp)
        protected = [ROOT / "verify.py", Path(__file__).with_name("jinja_route.ps1"), Path(__file__)]
        def hashes():
            return [hashlib.sha256(file.read_bytes()).digest() for file in protected]
        baseline = hashes()
        if plan:
            if lane:
                return run_plan(spec, folder, model, lane, effort=effort) if effort else run_plan(spec, folder, model, lane)
            return run_plan(spec, folder, model, effort=effort) if effort else run_plan(spec, folder, model)
        if lane:
            answer, served = generate_lane(spec, lane, effort) if effort else generate_lane(spec, lane)
        else:
            answer, served = (generate(spec, folder, model, effort) if effort else generate(spec, folder, model)), "chatgpt"
        if baseline != hashes():
            raise RuntimeError("Protected worker files changed. Nothing installed.")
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
        return f"Worker exit 0 via {served} · verify.py exit 0 · {len(files)} files in {dest} (not auto-loaded)"


class Toolkit:
    """Per-session local files. Nothing is executed or implicitly sent to a model."""

    commands = (
        "/projects", "/pwd", "/cd", "/ls", "/find", "/read", "/write", "/append", "/save",
        "/diff", "/apply", "/discard", "/undo", "/plugins",
    )
    limit = 128_000
    _protected = frozenset({
        "windows", "program files", "program files (x86)", "programdata",
        "system volume information", "$recycle.bin", "recovery", "boot", "efi",
        "documents and settings", "startup", ".git", ".ssh", ".gnupg", ".aws",
        ".azure", ".kube", ".docker", ".codex", ".codex-desktop", ".codex-pool",
        ".netrc", "_netrc", ".npmrc", ".pypirc", ".git-credentials", ".gitconfig",
        "ntuser.dat", "user data", "login data", "local state", "key4.db",
        "proxy_routes.json", "proxy_usage.json", "jinja_middleware.json",
        "config.local.yaml", "config.local.yml", "config.local.json",
        "proxy_routes.local.json", ".envrc", "credentials", ".vault-token",
        "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "private_map.json",
        "microsoft.powershell_profile.ps1", "profile.ps1", ".profile", ".bashrc",
        ".zshrc", ".bash_history", ".python_history", "consolehost_history.txt",
    })
    _private_name = re.compile(
        r"(?i)(?:^\.env(?:[.-]|$)|(?:^|[._-])(?:passwords?|credentials?|cookies?|"
        r"auth|secrets?|(?:api[_-]?)?keys?|tokens?|sessions?|wallet|keystore)(?:[._-]|$)"
        r"|\.(?:db|sqlite\d?)(?:[-.]|$)|\.local\.(?:ya?ml|json|toml|ini)$"
        r"|\.(?:pem|pfx|p12|kdbx|key|der|exe|lnk|dll|sys|url|reg)$)"
    )
    _sensitive = re.compile(
        r"(?i)(?:\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{10,}"
        r"|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\beyJ[\w-]+\.[\w.-]+"
        r"|-----BEGIN [^-]*PRIVATE KEY-----|bearer\s+[\w.+/-]{6,}"
        r"|(?:authorization|cookie|password|passphrase|api[_-]?key|private[_-]?key"
        r"|(?:access|refresh|session)[_-]?token|secret|token)[\"']?\s*[:=]\s*\S"
        r"|://[^\s/:]+:[^\s@]+@)"
    )

    def __init__(self, cwd=None):
        self.cwd = Path.cwd()
        self._pending = self._undo = None
        self._projects = ()
        self._visited = {}
        self._previous = None
        try:
            self.cwd = self._directory(str(cwd or self.cwd))
        except (RuntimeError, OSError):
            if cwd is not None:
                raise
            # Terminals started by Windows sometimes inherit System32.
            self.cwd = self._directory(str(Path.home()))
        self._visited[self.cwd] = None

    @staticmethod
    def _known_projects():
        """Read only the two local catalogs. Never register or trust a project here."""
        import tomllib

        for profile in (".codex-desktop", ".codex"):
            try:
                data = (Path.home() / profile / "config.toml").read_text(encoding="utf-8-sig")
                projects = tomllib.loads(data).get("projects", {})
            except (OSError, ValueError):
                continue
            if isinstance(projects, dict):
                for raw, entry in projects.items():
                    if isinstance(entry, dict) and entry.get("trust_level") == "trusted":
                        yield Path(raw)

    def _list_projects(self):
        choices = dict.fromkeys([self.cwd, *reversed(self._visited)])
        for path in self._known_projects():
            if path in choices or not path.is_absolute() or path.drive.startswith("\\"):
                continue
            try:
                choices[self._directory(path)] = None
            except (OSError, RuntimeError, ValueError):
                continue
        # Keep displayed numbers stable until the operator requests a fresh list.
        self._projects = tuple(choices)
        return "\n".join(
            f"@{n}  {path}" + ("  (current)" if path == self.cwd else "")
            for n, path in enumerate(self._projects, 1)
        )

    def _change_directory(self, name):
        name = name.strip()
        if name == "-":
            if self._previous is None:
                raise RuntimeError("No previous folder in this session.")
            name = self._previous
        elif re.fullmatch(r"@[0-9]+", name):
            if len(name) > 9 or not 1 <= int(name[1:]) <= len(self._projects):
                raise RuntimeError("Use /projects to list available folders.")
            name = self._projects[int(name[1:]) - 1]
        folder = self._directory(name)
        if folder != self.cwd:
            self._previous, self.cwd = self.cwd, folder
            self._visited.pop(folder, None)
            self._visited[folder] = None
        return str(self.cwd)

    @classmethod
    def _check_entry(cls, path):
        import stat

        name = path.name.casefold()
        if (
            name in cls._protected or cls._private_name.search(name)
            or cls._sensitive.search(name) or os.path.isreserved(name)
            or name.endswith((" ", ".")) or ":" in name
        ):
            raise RuntimeError("Protected path. Choose a regular local workspace file.")
        try:
            status = path.lstat()
        except FileNotFoundError:
            return None
        if (
            stat.S_ISLNK(status.st_mode)
            or getattr(status, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISREG(status.st_mode) or stat.S_ISDIR(status.st_mode))
            or (stat.S_ISREG(status.st_mode) and status.st_nlink > 1)
        ):
            raise RuntimeError("Links, reparse points and devices are unavailable.")
        return status

    def _path(self, raw):
        raw = os.fspath(raw).strip()
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
            raw = raw[1:-1]
        if not raw or re.search(r'[\x00-\x1f"]', raw):
            raise RuntimeError("Specify a local path. Quote paths containing spaces.")
        path = Path(raw).expanduser()
        if path.drive.startswith("\\") or (path.drive and not path.root):
            raise RuntimeError("Only local paths on this workstation are supported.")
        path = self.cwd / path
        if os.name == "nt":
            import ctypes

            if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6):
                raise RuntimeError("Choose a local drive.")
        # Inspect each component before walking past it, including before '..'.
        current = Path(path.anchor)
        for part in path.parts[1:]:
            if part == "..":
                current = current.parent
                continue
            current /= part
            self._check_entry(current)
        if current.resolve() != current:
            raise RuntimeError("Use an ordinary local path without aliases.")
        local_data = os.environ.get("LOCALAPPDATA")
        if (
            local_data
            and current.is_relative_to(Path(local_data).parent)
            and not current.is_relative_to(Path(local_data) / "Temp")
        ):
            raise RuntimeError("Application data is protected.")
        return current

    def _directory(self, raw):
        path = self._path(raw)
        if not path.is_dir():
            raise RuntimeError("Choose an existing directory.")
        return path

    @classmethod
    def _text(cls, data):
        if len(data) > cls.limit:
            raise RuntimeError("Use a UTF-8 text file up to 128,000 bytes.")
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            raise RuntimeError("Only plain UTF-8 text is supported.") from None
        if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]", text):
            raise RuntimeError("This file contains binary data or control codes.")
        if cls._sensitive.search(text):
            raise RuntimeError("Possible credentials detected. File operation stopped.")
        return text

    def _snapshot(self, path):
        import stat

        self._path(str(path))
        info = self._check_entry(path)
        if info is None:
            return None
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Choose a regular file.")
        with path.open("rb") as source:
            if not os.path.samestat(info, os.fstat(source.fileno())):
                raise RuntimeError("The file changed during read. Please retry.")
            data = source.read(self.limit + 1)
        self._text(data)
        return data, info.st_dev, info.st_ino, info.st_mtime_ns

    def edit_source(self, path):
        target = self._path(path)
        before = self._snapshot(target)
        if before is None:
            raise RuntimeError("File not found.")
        return str(target), self._text(before[0])

    def stage_edit(self, absolute_path_as_string, original_text, replaced_text):
        path = self._path(absolute_path_as_string)
        before = self._snapshot(path)
        if before is None or self._text(before[0]) != original_text:
            raise RuntimeError("The source changed. Read the current file and retry.")
        return self._stage(path, before, replaced_text)

    def _stage(self, path, before, text):
        if self._pending is not None:
            raise RuntimeError("Use /apply or /discard on the pending change first.")
        if not path.parent.is_dir():
            raise RuntimeError("The parent directory does not exist.")
        data = text.encode("utf-8")
        if before and before[0].startswith(b"\xef\xbb\xbf"):
            data = b"\xef\xbb\xbf" + data
        self._text(data)
        if before and data == before[0]:
            return "No changes."
        self._pending = (path, before, data)
        return self._diff()

    def _diff(self):
        from difflib import unified_diff

        if not self._pending:
            return "No pending changes."
        path, before, data = self._pending
        old = self._text(before[0]) if before else ""
        new = self._text(data)
        lines = unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True),
            fromfile=str(path) if before else "/dev/null", tofile=str(path),
        )
        preview = "".join(s if s.endswith(("\n", "\r")) else s + "\n\\ No newline at end of file\n" for s in lines)
        return (preview or f"Create empty file {path}\n") + "Pending. Use /apply or /discard."

    def _replace(self, path, expected, data):
        def check():
            if self._snapshot(path) != expected:
                raise RuntimeError("The file changed externally. Nothing was written.")

        check()
        if data is None:
            path.unlink()  # Only undo creation of the exact file we just wrote.
            return None
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=path.parent, prefix=".jinja-", delete=False
            ) as stream:
                tmp = Path(stream.name)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            check()
            # On Windows rename refuses to overwrite a newly appeared target.
            if expected is None:
                tmp.rename(path)
            else:
                tmp.replace(path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        written = self._snapshot(path)
        if written is None or written[0] != data:
            raise RuntimeError("The file changed immediately after the write. Check it before retrying.")
        return written

    def _list(self, directory, pattern=None):
        from fnmatch import fnmatchcase

        if pattern and any(c in pattern for c in "/\\:"):
            raise RuntimeError("Use /find with a filename glob, for example *.py.")
        pending = [directory]
        found = []
        inspected = 0
        while pending:
            folder = pending.pop()
            try:
                entries = os.scandir(self._path(folder))
            except (OSError, RuntimeError):
                if folder == directory:
                    raise
                continue
            with entries:
                for entry in entries:
                    inspected += 1
                    if inspected > 10000 or len(found) >= 200:
                        return "\n".join(sorted(found) + ["… listing limited. Use /cd to narrow the search."])
                    path = Path(entry.path)
                    try:
                        if self._check_entry(path) is None:
                            continue
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except (OSError, RuntimeError):
                        continue
                    if pattern and is_dir:
                        pending.append(path)
                    elif not pattern or fnmatchcase(entry.name.casefold(), pattern.casefold()):
                        found.append(str(path.relative_to(directory)) + (os.sep if is_dir else ""))
        return "\n".join(sorted(found, key=str.casefold)) or "No matching entries."

    def run(self, verb, tail="", last_answer=""):
        if verb not in self.commands:
            return None
        try:
            return self._run(verb, tail, last_answer)
        except OSError as exc:
            raise RuntimeError(f"Local file operation failed ({type(exc).__name__}).") from None

    def _run(self, verb, tail, last_answer):
        if tail.strip() and verb in ("/projects", "/pwd", "/apply", "/diff", "/discard", "/undo", "/plugins"):
            raise RuntimeError(f"{verb} takes no arguments.")
        if verb == "/projects":
            return self._list_projects()
        if verb == "/cd":
            return self._change_directory(tail)
        if verb == "/pwd":
            return str(self.cwd)
        if verb == "/ls":
            return self._list(self._directory(tail or "."))
        if verb == "/find":
            return self._list(self._directory("."), tail.strip().strip('"') or "*")
        if verb == "/read":
            return self.edit_source(tail)[1]
        if verb == "/plugins":
            directory = self._path(str(ROOT / "plugins"))
            outputs = []
            if directory.is_dir():
                for child in directory.iterdir():
                    if not re.fullmatch(r"dag_[a-zA-Z0-9_-]+", child.name):
                        continue
                    try:
                        if self._check_entry(child) and child.is_dir():
                            outputs.append(child.name)
                    except (OSError, RuntimeError):
                        continue
            return (
                "Built-ins  " + " ".join(self.commands)
                + "\nLocal DAG output folders (not loaded)\n"
                + ("\n".join(sorted(outputs)) or "None")
            )
        if verb in ("/write", "/append", "/save"):
            if verb == "/save":
                if not last_answer:
                    raise RuntimeError("No assistant reply to save in this tab.")
                name, text = tail, last_answer
            else:
                match = re.fullmatch(r'\s*(?:"([^"]+)"|(\S+))\s(.*)', tail, re.DOTALL)
                if not match:
                    raise RuntimeError(f'Use {verb} "path" text')
                name, text = match[1] or match[2], match[3]
            path = self._path(name)
            before = self._snapshot(path)
            if verb == "/append" and before:
                text = self._text(before[0]) + text
            return self._stage(path, before, text)
        if verb == "/diff" or (verb in ("/apply", "/discard") and not self._pending):
            return self._diff()
        if verb == "/discard":
            self._pending = None
            return "Pending change discarded."
        if verb == "/apply":
            path, before, data = self._pending
            after = self._replace(path, before, data)
            self._undo = (path, after, before[0] if before else None)
            self._pending = None
            return f"Saved {path}. Use /undo to restore the previous state."
        if self._pending:
            raise RuntimeError("Use /apply or /discard first.")
        if not self._undo:
            return "Nothing to undo."
        path, after, prior = self._undo
        self._replace(path, after, prior)
        self._undo = None
        return f"Undid the last write to {path}."
