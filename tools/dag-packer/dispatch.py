"""Run exported bundles through headless Codex or isolated local proxy lanes.

The worker only ever sees a copy of its bundle. A result is promoted to the real bundle
when the verifier failed before the run, nothing but the target file changed, and the
pristine verifier passes against the new target.
"""
import argparse
import base64
import contextlib
import copy
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import time
import tomllib
from pathlib import Path

TARGETS = ("worker.py",)
LANES = {"astra": "astra_pool", "alt": "alt_pool", "auto": "astra_pool"}
ROUTE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
# Named for reporting. Every path outside the targets is protected, listed here or not.
HARNESS = ("SPEC.txt", "TASK.md", "contract.json", "verify_worker.py", ".codex/config.toml")
HARNESS_BROKEN = 3  # verify_worker.py exit status for a defect outside worker.py
STALE_SECONDS = 24 * 3600

MEMORY_SETTINGS = (
    "features.memories=false", "memories.use_memories=false", "memories.generate_memories=false",
    "memories.dual_write=false", "memories.disable_on_external_context=true",
)
MEMORY_ARGS = tuple(arg for setting in MEMORY_SETTINGS for arg in ("-c", setting))
FLAGS = ("--strict-config", "--ephemeral", "--skip-git-repo-check", "--json")
ISOLATION = {
    "approval_policy": "never",
    "web_search": "disabled",
    "project_doc_max_bytes": 0,
    "allow_login_shell": False,
    "check_for_update_on_startup": False,
    "cli_auth_credentials_store": "file",
    "analytics": {"enabled": False},
    "history": {"persistence": "none"},
    "features": {"memories": False, "plugins": False, "apps": False,
                 "daemon_auto_start": False},
    "memories": {"use_memories": False, "generate_memories": False, "dual_write": False,
                 "disable_on_external_context": True},
    "skills": {"include_instructions": False, "bundled": {"enabled": False}},
    "windows": {"sandbox": "unelevated"},
}
# Other isolation keys are dropped if a build rejects them. Without these it must not run.
REQUIRED = {"project_doc_max_bytes", *(setting.partition("=")[0] for setting in MEMORY_SETTINGS)}
RUNTIME_KEYS = ("model", "model_reasoning_effort", "model_provider")
ENVIRONMENT = {
    "APPDATA", "COMPUTERNAME", "COMSPEC", "HOME", "HOMEDRIVE", "HOMEPATH", "HTTPS_PROXY",
    "HTTP_PROXY", "LANG", "LC_ALL", "LOCALAPPDATA", "NO_PROXY", "NUMBER_OF_PROCESSORS", "OS",
    "PATHEXT", "PROCESSOR_ARCHITECTURE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMW6432", "PUBLIC", "SSL_CERT_DIR", "SSL_CERT_FILE", "SYSTEMDRIVE", "SYSTEMROOT",
    "TZ", "USERDOMAIN", "USERNAME", "USERPROFILE", "WINDIR",
}


class DispatchError(Exception):
    """The run failed a safety or transport check."""


# Integrity

def snapshot(root):
    """Fingerprint every entry except Python bytecode, without following links."""
    found = {}

    def scan(folder, prefix):
        for entry in os.scandir(folder):
            name = prefix + entry.name
            if entry.is_symlink() or entry.is_junction():
                found[name] = "link:" + os.readlink(entry.path)
            elif entry.is_dir():
                if entry.name != "__pycache__":
                    found[name] = "folder"
                scan(entry.path, name + "/")
            elif not (prefix.endswith("__pycache__/") and entry.name.endswith(".pyc")):
                found[name] = "sha256:" + hashlib.sha256(Path(entry.path).read_bytes()).hexdigest()

    scan(root, "")
    return found


def violations(before, after, targets):
    """List every difference except a target that is still a regular file."""
    out = []
    for path in sorted(before.keys() | after.keys()):
        old, new = before.get(path), after.get(path)
        if old == new or (path in targets and (new or "").startswith("sha256:")):
            continue
        out.append({"path": path, "protected": path in HARNESS,
                    "change": "added" if old is None else "deleted" if new is None else "modified"})
    return out


# Processes

def kill_tree(process):
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(process.pid)], capture_output=True)
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, 9)
    process.wait()


def execute(cmd, *, cwd, env, timeout, log):
    """Return (status or None on timeout, stdout, stderr).

    Output goes to disk, so a grandchild that outlives the command cannot block us.
    """
    paths = [log.with_name(log.name + suffix) for suffix in (".out", ".err")]
    with paths[0].open("wb") as out, paths[1].open("wb") as err:
        process = subprocess.Popen([str(c) for c in cmd], cwd=cwd, env=env, stdout=out, stderr=err,
                                   stdin=subprocess.DEVNULL, start_new_session=os.name != "nt")
        try:
            status = process.wait(timeout)
        except subprocess.TimeoutExpired:
            kill_tree(process)
            status = None
        except BaseException:
            kill_tree(process)
            raise
    return status, *(p.read_text(encoding="utf-8", errors="replace") for p in paths)


def worker_env(root, extra=()):
    """Pass an allowlist, so unrelated credentials in our environment stay here."""
    env = {k: v for k, v in os.environ.items() if k.upper() in ENVIRONMENT or k in extra}
    # The Store build of pwsh cannot start under Codex's restricted token, and Store
    # python is a stub. This interpreter goes first because it has jsonschema.
    path = [str(Path(sys.executable).parent)]
    path += [p for p in os.environ.get("PATH", "").split(os.pathsep)
             if p and "windowsapps" not in p.lower()]
    temp = root / "tmp"
    temp.mkdir(exist_ok=True)
    return env | {"PATH": os.pathsep.join(path), "PYTHONDONTWRITEBYTECODE": "1",
                  "TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp)}


def verify(root, name, bundle, timeout, overlay=None, *, isolated=False):
    """Run the bundle's own verifier in a fresh copy, with target files laid over it."""
    folder = root / name
    copy_bundle(bundle, folder)
    for target, data in (overlay or {}).items():
        (folder / target).write_bytes(data)
    command = [sys.executable, "-B", folder / "verify_worker.py"]
    if isolated:
        if (folder / "verify_worker.py").read_bytes() != Path(__file__).with_name("verify_worker.py").read_bytes():
            raise DispatchError("re-export this bundle with the current verifier")
        command = [sys.executable, "-I", "-B", folder / "verify_worker.py", "--isolated"]
    status, out, err = execute(command, cwd=folder,
                               env=worker_env(root), timeout=timeout, log=root / name)
    if isolated:
        return status, {0: "", 1: "worker checks failed", None: "timed out"}.get(
            status, "check the harness and bubblewrap runtime")
    lines = (err or out).strip().splitlines()
    return status, "timed out" if status is None else lines[-1][:300] if lines else ""


# Disposable state

def copy_bundle(source, destination):
    shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__"))


def default_runs_dir():
    # Codex refuses to set up its helpers when CODEX_HOME is under the system temp folder.
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "dag-packer" / "runs"
    return Path.home() / ".cache" / "dag-packer" / "runs"


def remove(root):
    """Delete a run folder, credentials first. Return whether it is gone."""
    def writable(function, path, _):
        os.chmod(path, stat.S_IWRITE)
        function(path)

    with contextlib.suppress(OSError):
        (root / "home" / "auth.json").unlink()
    for delay in (0, 0.2, 0.5, 1, 2):
        time.sleep(delay)
        with contextlib.suppress(OSError):
            shutil.rmtree(root, onexc=writable)
        if not root.exists():
            return True
    return False


@contextlib.contextmanager
def disposable(runs_dir):
    """Yield a fresh folder that is removed afterwards, and clear crashed runs."""
    runs_dir.mkdir(parents=True, exist_ok=True)
    for old in runs_dir.glob("run-*"):
        with contextlib.suppress(OSError):
            if time.time() - old.stat().st_mtime > STALE_SECONDS:
                remove(old)
    # On Windows mode 0o700 means an owner-only ACL, which a sandboxed shell cannot even
    # resolve as a parent of its workspace. Only the home gets one, in prepare_home.
    root = runs_dir / f"run-{secrets.token_hex(8)}"
    root.mkdir(0o777 if os.name == "nt" else 0o700)
    try:
        yield root
    finally:
        if not remove(root):
            print(f"could not remove {root}, delete it by hand", file=sys.stderr)


# Codex home

def to_toml(table, path=()):
    def scalar(value):
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (int, float)):
            return repr(value)
        if isinstance(value, str):
            return json.dumps(value, ensure_ascii=False)
        if isinstance(value, list):
            return "[" + ", ".join(map(scalar, value)) + "]"
        raise DispatchError(f"cannot copy a {type(value).__name__} setting")

    lines = ["[" + ".".join(map(json.dumps, path)) + "]"] if path else []
    lines += [f"{json.dumps(k)} = {scalar(v)}" for k, v in table.items() if not isinstance(v, dict)]
    text = "\n".join(lines) + "\n"
    return text + "".join(to_toml(v, (*path, k)) for k, v in table.items() if isinstance(v, dict))


def token_expiry(token):
    try:
        body = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))["exp"]
    except (IndexError, KeyError, ValueError):
        return None


def minimal_auth(source, lifetime):
    """Return (runtime settings, auth.json or None, environment names) from a real home.

    The refresh token is left out. Codex rotates it on use, so a disposable home that
    refreshed would discard the new one and sign the real home out.
    """
    config_path, auth_path = source / "config.toml", source / "auth.json"
    config = tomllib.loads(config_path.read_text("utf-8-sig")) if config_path.is_file() else {}
    runtime = {k: config[k] for k in RUNTIME_KEYS if k in config}
    provider = config.get("model_providers", {}).get(runtime.get("model_provider"))
    names = []
    if provider is not None:
        runtime["model_providers"] = {runtime["model_provider"]: provider}
        names = [n for n in (provider.get("env_key"),
                             *provider.get("env_http_headers", {}).values()) if n]
        missing = [n for n in names if not os.environ.get(n)]
        if missing:
            raise DispatchError(f"provider needs {', '.join(missing)} in the environment")
        if not provider.get("requires_openai_auth"):
            return runtime, None, names
    if not auth_path.is_file():
        raise DispatchError(f"no auth.json in {source}, pass --auth-home")
    auth = json.loads(auth_path.read_bytes())
    if auth.get("OPENAI_API_KEY"):
        kept = {k: auth[k] for k in ("auth_mode", "OPENAI_API_KEY") if k in auth}
        return runtime, json.dumps(kept).encode(), names
    tokens = auth.get("tokens") or {}
    if not tokens.get("access_token"):
        raise DispatchError(f"no usable credentials in {auth_path}")
    expiry = token_expiry(tokens["access_token"])
    if expiry is not None and expiry < time.time() + lifetime:
        raise DispatchError("the access token expires during this run, open Codex to renew it")
    auth["tokens"] = tokens | {"refresh_token": ""}
    return runtime, json.dumps(auth).encode(), names


def drop(settings, dotted):
    *parents, leaf = dotted.split(".")
    for key in parents:
        settings = settings[key]
    del settings[leaf]


def find_codex():
    """Prefer the Windows app's own codex.exe, then whatever is on PATH."""
    if os.name == "nt":
        shell = Path(os.environ["SYSTEMROOT"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        query = "(Get-AppxPackage OpenAI.Codex | Select-Object -Last 1).InstallLocation"
        found = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", query],
                               capture_output=True, text=True).stdout.strip()
        exe = Path(found, "app", "resources", "codex.exe")
        if found and exe.is_file():
            return exe
    if found := shutil.which("codex"):
        return Path(found)
    raise DispatchError("codex not found, pass --codex")


def prepare_home(codex, root, sandbox, runtime=None, auth=None, env_names=()):
    """Write a home from nothing, keeping only settings this codex build accepts.

    --strict-config makes codex itself the judge. The missing output schema stops it
    right after the config loads, before any session or network request.
    """
    home = root / "home"
    home.mkdir(0o700)  # owner only, so the sandboxed worker cannot read the credentials
    env = worker_env(root, env_names) | {"CODEX_HOME": str(home)}
    ask = {"cwd": root, "env": env, "timeout": 60, "log": root / "probe"}
    _, version, _ = execute([codex, "--version"], **ask)
    _, usage, _ = execute([codex, "exec", "--help"], **ask)
    absent = [f for f in FLAGS if not re.search(rf"(?<![\w-]){f}(?![\w-])", usage)]
    if absent:
        raise DispatchError(f"this codex build lacks {', '.join(absent)}")

    settings = copy.deepcopy(ISOLATION) | {"default_permissions": sandbox} | (runtime or {})
    required = set(REQUIRED) | {"default_permissions"}
    if env_names:  # codex needs these, the shells it starts for the worker do not
        settings["shell_environment_policy"] = {"inherit": "all", "exclude": list(env_names)}
        required.add("shell_environment_policy.exclude")
    dropped = []
    while True:
        (home / "config.toml").write_text(to_toml(settings), encoding="utf-8")
        _, _, err = execute([codex, "exec", "--strict-config", "--skip-git-repo-check",
                             "--output-schema", root / "missing.json", "probe"], **ask)
        if "output schema" in err:
            break
        unknown = re.search(r"unknown configuration field `([^`]+)`", err)
        key = unknown[1] if unknown else None
        if key is None or key in required or key.split(".")[0] not in ISOLATION:
            detail = key or (err.strip().splitlines() or ["no message"])[-1][:300]
            raise DispatchError(f"this codex build rejects the isolation config: {detail}")
        drop(settings, key)
        dropped.append(key)
    if auth is not None:
        (home / "auth.json").write_bytes(auth)
    return env, {"version": version.strip(), "flags": list(FLAGS), "dropped": dropped,
                 "settings": {k: v for k, v in settings.items() if k in ISOLATION}}


# Local proxy. Never forward the task ticket, harness, alias map, home or machine credentials.

def lane_contract(path):
    from normalizer import read
    if path.stat().st_size > 2048:
        raise DispatchError("expected an exported contract of at most 2048 bytes")
    unit = read(path)
    if not isinstance(unit, dict) or set(unit) != {"input", "output", "tests", "id"}:
        raise DispatchError("invalid exported contract")
    data = json.dumps(unit, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if re.search(r'(?i)sk-[\w-]{12,}|gh[pousr]_\w{12,}|eyJ[\w-]+\.[\w.-]+|bearer\s+\S+|'
                 r'-----BEGIN [^"]*PRIVATE KEY|(?:api[_-]?key|authorization|cookie|password|'
                 r'(?:access|refresh)[_-]?token|secret)"?\s*[:=]|\$(?:ref|dynamicRef)"\s*:', data):
        raise DispatchError("remove credentials or external references from the contract")
    return data


def lane_events(response, deadline):
    """Bound the stream and require valid, complete SSE frames."""
    size, data = 0, []
    for raw in response:
        size += len(raw)
        if size > 2 << 20 or time.monotonic() >= deadline:
            raise DispatchError("proxy stream exceeded its limits")
        raw = raw.rstrip(b"\r\n")
        if raw.startswith(b"data:"):
            data.append(raw[5:].lstrip())
        elif not raw and data:
            frame = b"\n".join(data)
            data.clear()
            if frame == b"[DONE]":
                break
            yield json.loads(frame)


def lane_source(response, requested, deadline):
    """Only a final completed answer may become source. Never join two attempts."""
    served = response.getheader("x-proxy-lane")
    if (response.status != 200 or response.getheader("x-proxy-rerouted") or
            not ROUTE.fullmatch(response.getheader("x-proxy-route", "")) or
            not response.getheader("content-type", "").lower().startswith("text/event-stream") or
            served not in ({LANES[requested]} if requested != "auto" else set(LANES.values()))):
        raise DispatchError(f"proxy lane rejected the request (HTTP {response.status})")
    chunks = []
    for event in lane_events(response, deadline):
        kind = event["type"]
        if kind == "proxy.stream_reset":
            if ((requested != "auto" and not (requested == "astra" and event.get("lane") == served == "astra_pool"
                    and re.fullmatch(r"(?:[a-z0-9.-]+[./])?gpt-6\.3-astra(?::batch|-\d{4}-\d\d-\d\d)?",event.get("model",""))))
                    or event.get("lane") not in {served, "alt_pool"} or
                    not ROUTE.fullmatch(event.get("route", ""))):
                raise DispatchError("unexpected worker lane change")
            served = event["lane"]
            chunks.clear()
        elif kind == "response.output_text.delta":
            chunks.append(event["delta"])
        elif kind == "response.completed":
            result = event["response"]
            if result.get("status") != "completed" or result.get("error") or result.get("incomplete_details"):
                break
            output = []
            for item in result.get("output", []):
                if item.get("type") == "reasoning":
                    continue
                if item.get("type") != "message" or item.get("status", "completed") != "completed":
                    raise DispatchError("unexpected worker output")
                for part in item.get("content", []):
                    if part.get("type") != "output_text":
                        raise DispatchError("worker did not return a text answer")
                    output.append(part["text"])
            text = "".join(output or chunks).strip()
            if output and chunks and text != "".join(chunks).strip():
                raise DispatchError("inconsistent final worker response")
            fenced = re.fullmatch(r"\x60{3}(?:python|py)?\s*\n(.*?)\n\x60{3}", text, re.S | re.I)
            source = (fenced[1] if fenced else text).strip()
            if not source or len(source.encode()) > 65536:
                raise DispatchError("expected a nonempty Python worker up to 64 KiB")
            return served, source + "\n"
        elif (kind in {"error", "response.failed", "response.incomplete", "response.cancelled"}
              or "refusal" in kind or event.get("part", {}).get("type") == "refusal"
              or any(p.get("type") == "refusal" for p in event.get("item", {}).get("content", []))):
            break
    raise DispatchError("proxy worker returned no completed answer")


EFFORTS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")


def reasoning_fields(level):
    if not level:
        return {}
    if level not in EFFORTS:
        raise DispatchError("Unsupported effort. Choose " + ", ".join(EFFORTS))
    if level == "persistent":
        return {"reasoning": {"experimental": {"persistent": {"deadline": "24h"}}}, "tools": [{"type": "clock"}]}
    return {"reasoning": {"effort": level}}


def worker_port():
    port = int(os.environ.get("JINJA_WORKER_PORT", "8787"))
    if not 1024 <= port <= 65535 or port in (18765, 18766, 18768, 18770, 18779, 62192):
        raise DispatchError("Invalid loopback worker port")
    return port


def proxy_worker(folder, requested, timeout, effort=None):
    worker_port()
    unit = lane_contract(folder / "contract.json")
    task = ("Return only Python source defining handle(payload: dict) -> dict for this JSON contract. "
            "Use the standard library, no tools or I/O.\n" + unit)
    served, source = request_source(task, requested, timeout, effort)
    (folder / "worker.py").write_text(source, encoding="utf-8")
    return {"requested": requested, "lane": served, "stateless": True, "verifier": "bubblewrap"}


def request_source(task, requested, timeout, effort):
    port = worker_port()
    mode = "auto" if requested == "auto" else "strict"
    body = json.dumps({**reasoning_fields(effort), "input": [{"role": "user", "content": task}], "stream": True, "store": False})
    headers = {"content-type": "application/json", "accept": "text/event-stream",
               "x-proxy-worker": "1", "x-proxy-routing": mode, "x-proxy-stream-reset": "1"}
    deadline = time.monotonic() + timeout
    try:
        # HTTPConnection never follows redirects, consults netrc or reads proxy env vars.
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=min(timeout, 10))) as conn:
            conn.request("GET", "/health/routes")
            with conn.getresponse() as response:
                if response.status != 200:
                    raise DispatchError("proxy health unavailable")
                health = json.loads(response.read(1 << 20))
        if port != 8787 and health.get("build_id") not in ("astra-local-2.1","astra-local-2.2"):
            raise DispatchError("Unverified proxy build")
        if (health.get("stateless") is not True or health.get("no_downgrade") is not True or
                health.get("worker_isolation") is not True or mode not in health.get("routing_modes", [])):
            raise DispatchError("proxy lacks isolated worker routing")
        with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)) as conn:
            conn.request("POST", f"/lanes/{LANES[requested]}/v1/responses", body, headers)
            with conn.getresponse() as response:
                served, source = lane_source(response, requested, deadline)
    except (OSError, http.client.HTTPException, ValueError, AttributeError, TypeError, KeyError, RecursionError):
        raise DispatchError("invalid or interrupted proxy response") from None
    return served, source


# Runs

def last_error(events, err):
    found = ""
    for line in events.splitlines():
        with contextlib.suppress(ValueError, AttributeError):
            event = json.loads(line)
            if event.get("type") in ("error", "turn.failed"):
                found = str(event.get("message") or event.get("error"))
    return (found or err.strip())[-300:]


def dispatch(bundle, *, codex=None, auth_home=None, targets=TARGETS, sandbox=":workspace", timeout=900,
             verify_timeout=60, runs_dir=None, model=None, effort=None, lane=None):
    """Run one bundle and return a report. Only status "accepted" changes the bundle."""
    bundle = Path(bundle).resolve()
    if not (bundle / "verify_worker.py").is_file():
        raise DispatchError(f"{bundle} is not an exported bundle")
    before = snapshot(bundle)
    if any(v.startswith("link:") for v in before.values()):
        raise DispatchError("a bundle must not contain links")
    if set(targets) & set(HARNESS):
        raise DispatchError("a harness file cannot be a target")
    if lane is not None:
        if lane not in LANES or tuple(targets) != TARGETS or sandbox != ":workspace":
            raise DispatchError("proxy workers require an isolated worker.py target")
        lane_contract(bundle / "contract.json")
    ticket = next((n for n in ("TASK.md", "SPEC.txt") if n in before), None)
    if ticket is None:
        raise DispatchError("the bundle has no TASK.md or SPEC.txt")
    report = {"bundle": bundle.name, "status": "error", "violations": []}

    with disposable(runs_dir or default_runs_dir()) as root:
        status, detail = verify(root, "red", bundle, verify_timeout, isolated=lane is not None)
        report["before"] = {"exit": status, "detail": detail}
        if status == 0:
            report["status"] = "already_passing"
        elif status is None or status == HARNESS_BROKEN or (lane and status != 1):
            report["status"] = "harness_broken"
        else:
            work = root / "work"
            copy_bundle(bundle, work)
            if lane:
                if snapshot(work) != before:
                    raise DispatchError("bundle changed before worker dispatch")
                try:
                    report["proxy"] = proxy_worker(work, lane, timeout, effort) if effort else proxy_worker(work, lane, timeout)
                    status, detail = 0, ""
                except DispatchError as exc:
                    status, detail = 1, str(exc)
            else:
                runtime, auth, env_names = minimal_auth(Path(auth_home), timeout)
                runtime |= {k: v for k, v in (("model", model), ("model_reasoning_effort", effort)) if v}
                env, report["codex"] = prepare_home(codex, root, sandbox, runtime, auth, env_names)
                prompt = f"Follow {ticket} in the current directory. Edit only {', '.join(targets)}."
                home = Path(env["CODEX_HOME"])
                protected = (home / "config.toml", Path(__file__), Path(__file__).with_name("verify_worker.py"))
                def guard():
                    return [hashlib.sha256(path.read_bytes()).digest() for path in protected]
                baseline = guard()
                forbidden = [home / name for name in ("memories", "memories_v2", "AGENTS.md", "AGENTS.override.md")]
                if any(os.path.lexists(path) for path in forbidden):
                    raise DispatchError("contaminated worker home")
                status, events, err = execute([codex, "exec", *FLAGS, *MEMORY_ARGS, "-C", work, prompt],
                                              cwd=work, env=env, timeout=timeout, log=root / "codex")
                if guard() != baseline or any(os.path.lexists(path) for path in forbidden):
                    raise DispatchError("worker isolation or verifier changed")
                detail = last_error(events, err) if status else "timed out" if status is None else ""
            report["worker"] = {"exit": status, "detail": detail}
            report["violations"] = violations(before, snapshot(work), targets)
            if report["violations"]:
                report["status"] = "tampered"
            elif status != 0:
                report["status"] = "worker_failed"
            else:
                results = {t: (work / t).read_bytes() for t in targets if (work / t).is_file()}
                status, detail = verify(root, "green", bundle, verify_timeout, results, isolated=lane is not None)
                report["after"] = {"exit": status, "detail": detail}
                if status != 0:
                    report["status"] = "verification_failed"
                elif snapshot(bundle) != before:
                    report["status"] = "bundle_changed"
                else:
                    for target, data in results.items():
                        pending = bundle / (target + ".pending")
                        pending.write_bytes(data)
                        os.replace(pending, bundle / target)
                    report["status"] = "accepted"
    report["cleaned"] = not root.exists()
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("bundles", nargs="*", type=Path, help="exported bundle folders")
    p.add_argument("--probe", action="store_true", help="show what this codex build accepts and stop")
    p.add_argument("--codex", type=Path, help="codex executable (default: the Windows app's)")
    p.add_argument("--lane", choices=tuple(LANES), help="use a stateless local proxy lane instead of Codex")
    p.add_argument("--auth-home", type=Path,
                   default=Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex"),
                   help="real Codex home to take credentials and model settings from")
    p.add_argument("--target", action="append", help="file the worker may change (default: worker.py)")
    p.add_argument("--model")
    p.add_argument("--effort", choices=EFFORTS, default="medium")
    p.add_argument("--timeout", type=float, default=900, help="seconds per worker")
    p.add_argument("--runs-dir", type=Path)
    p.add_argument("--full-access", action="store_true", help="run the worker without a sandbox")
    a = p.parse_args()
    if bool(a.bundles) == a.probe:
        p.error("pass bundle folders or --probe")
    if a.lane and (a.probe or a.codex or a.model or a.full_access):
        p.error("a proxy lane cannot use Codex options or --full-access")
    sandbox = ":danger-full-access" if a.full_access else ":workspace"
    try:
        codex = None if a.lane else a.codex or find_codex()
        if a.probe:
            with disposable(a.runs_dir or default_runs_dir()) as root:
                print(json.dumps(prepare_home(codex, root, sandbox)[1], indent=2))
            return 0
    except (DispatchError, OSError) as exc:
        p.error(str(exc))
    good = True
    for bundle in a.bundles:
        try:
            report = dispatch(bundle, codex=codex, auth_home=a.auth_home, sandbox=sandbox,
                              targets=tuple(a.target or TARGETS), timeout=a.timeout,
                              runs_dir=a.runs_dir, model=a.model, effort=a.effort, lane=a.lane)
        except (DispatchError, OSError, ValueError) as exc:
            report = {"bundle": bundle.name, "status": "error", "detail": str(exc)}
        print(json.dumps(report), flush=True)
        good = good and report["status"] == "accepted" and report["cleaned"]
        if not good:
            break
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
