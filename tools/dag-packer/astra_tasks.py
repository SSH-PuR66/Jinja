"""PowerShell runner backend. Keep private names and verification outside the worker."""
import argparse
import ast
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from dispatch import remove, worker_env
from normalizer import build, export_bundles, known_aliases, read, wire_plan


def discover(url, *, require_middleware=False):
    endpoints = [url.rstrip("/").removesuffix("/v1")] if url else [
        f"http://127.0.0.1:{port}" for port in (8790, 8789, 8788, 8787)]
    for endpoint in endpoints:
        if not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}", endpoint):
            raise ValueError("expected a loopback HTTP proxy")
        conn = http.client.HTTPConnection(endpoint[7:], timeout=2)
        try:
            conn.request("GET", "/health/routes")
            response = conn.getresponse()
            if response.status != 200:
                continue
            data = json.loads(response.read(1048576))
            if not url and not str(data.get("build_id", "")).startswith("astra-local-"):
                continue
            if require_middleware:
                mw = data.get("middleware", {})
                if not (mw.get("enabled") and mw.get("response_retry") and data.get("cross_lane_to_alt")):
                    raise RuntimeError("Astra middleware or retry unavailable")
            routes = data.get("routes", [])
            if not routes:
                routes = [dict(row, lane="astra_pool")
                          for row in data.get("lanes", {}).get("astra_pool", [])]
            if isinstance(routes, dict):
                routes = [dict(r, route=name) for name, r in routes.items()]
            ready = [r for r in routes if r.get("ready", r.get("status") == "ready")]
            if ready or url:
                return endpoint, ready
        except (OSError, ValueError, http.client.HTTPException, AttributeError, TypeError):
            continue
        finally:
            conn.close()
    raise ValueError("no ready Astra proxy")


ASTRA_PATH = "/lanes/astra_pool/v1"


def astra_base_url(endpoint):
    # The generic /v1 endpoint uses a separate upstream from the desktop lane.
    return endpoint.rstrip("/") + ASTRA_PATH


def report(endpoint, routes):
    print("Proxy", endpoint)
    print("Route\tLane\tWire API\tReasoning efforts")
    for row in routes:
        efforts = row.get("supported_reasoning_efforts", row.get("reasoning_efforts", row.get("efforts", [])))
        if isinstance(efforts, list):
            efforts = ",".join(str(e.get("effort")) if isinstance(e, dict) else str(e) for e in efforts)
        print(row.get("route") or row.get("name") or row.get("id"), row.get("lane"),
              row.get("wire_api") or "unspecified", efforts or "unknown", sep="\t")


def fingerprint(root):
    result = {}
    def visit(path):
        if path.is_symlink() or path.is_junction():
            raise ValueError("links forbidden")
        key = path.relative_to(root).as_posix()
        if path.is_dir():
            result[key] = None
            for child in path.iterdir():
                visit(child)
        elif path.is_file() and path.stat().st_nlink == 1:
            result[key] = hashlib.sha256(path.read_bytes()).digest()
        else:
            raise ValueError("unexpected filesystem entry")
    visit(root)
    return result


def gate(folder, baseline, target):
    current = fingerprint(folder)
    if current.keys() != baseline.keys() or any(
            current[k] != v for k, v in baseline.items() if k != target) or not current[target]:
        raise ValueError("protected bundle changed")
    return current


def verify(folder, env):
    result = subprocess.run([sys.executable, "-IB", "verify_worker.py", "--isolated"],
                            cwd=folder, env=env, capture_output=True, timeout=60)
    if result.returncode not in (0, 1):
        raise ValueError("verification harness unavailable")
    # Relay only verifier diagnostics, never arbitrary worker exception contents.
    tail = result.stderr.decode(errors="replace").strip().splitlines()
    error = tail[-1] if tail else ""
    if not re.fullmatch(r"AssertionError: (example|challenge) \d+ (failed|must raise \w+)", error):
        error = "Verification failed. Run python verify_worker.py and fix the implementation."
    return result.returncode == 0, error


@contextmanager
def worker_directory():
    # Windows may briefly hold sandbox files open after the CLI exits.
    root = Path(__file__).parent / (".astra-" + uuid.uuid4().hex)
    root.mkdir(0o777 if sys.platform == "win32" else 0o700)
    try:
        yield root
    finally:
        if not remove(root):
            raise ValueError("worker cleanup failed")


def desktop_source(endpoint, model, effort, prompt):
    """A codex_profile returns source as text and cannot invoke client tools."""
    conn = http.client.HTTPConnection(endpoint[7:], timeout=900)
    body = {"input": [{"role": "user", "content": prompt}], "store": False,
            "stream": True, "reasoning": {"effort": effort}}
    try:
        conn.request("POST", ASTRA_PATH + "/responses", json.dumps(body),
                     {"Content-Type": "application/json", "Accept": "text/event-stream",
                      "User-Agent": "OpenAI/Python 1.68.2"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"desktop HTTP {response.status}")
        for header, expected in (("lane", "astra_pool"), ("route", "desktop"),
                                 ("model", model), ("effort", effort)):
            if response.getheader("x-proxy-" + header) != expected:
                raise ValueError("unexpected desktop " + header)
        chunks = []
        for line in response:
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            if not data:
                continue
            event = json.loads(data)
            kind = event.get("type")
            if kind == "response.output_text.delta":
                chunks.append(event["delta"])
            elif kind == "response.completed" and chunks:
                return "".join(chunks)
            elif kind in ("response.failed", "error", "response.incomplete"):
                break
        raise ValueError("desktop response incomplete")
    finally:
        conn.close()


def completion_text(response):
    if response.getheader("Content-Type", "").startswith("text/event-stream"):
        parts, total, stopped = [], 0, False
        for line in response:
            total += len(line)
            if total > 4194304:
                raise ValueError("refiner oversized stream")
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                break
            event = json.loads(payload)
            if "error" in event:
                raise ValueError("refiner stream failed")
            if not event.get("choices"):
                continue
            choice = event["choices"][0]
            parts.append(choice.get("delta", {}).get("content") or "")
            if choice.get("finish_reason"):
                stopped = choice["finish_reason"] == "stop"
                break
        if stopped:
            return "".join(parts)
    else:
        choice = json.loads(response.read(1048576))["choices"][0]
        if choice["finish_reason"] == "stop":
            return choice["message"]["content"]
    raise ValueError("refiner incomplete")


def unfence(source):
    fenced = re.fullmatch(r"\s*```[\w+-]*\r?\n(.*?)\r?\n```\s*", source, re.S)
    if fenced:
        return fenced[1]
    blocks = re.findall(r"(?m)^```[\w+-]*\r?\n(.*?)\r?\n```[ \t]*$", source, re.S)
    return blocks[0] if len(blocks) == 1 else source


def refine_source(draft, target):
    """Send the full candidate, never the private map or conversation history."""
    body = {"model": "OBLITERATUS", "temperature": 0,
            "max_tokens": min(16384, max(128, len(draft.encode()) + 64)),
            "messages": [{"role": "user", "content":
                f"Rewrite the complete {target} in one fenced code block. Add a concise "
                "function docstring and improve readability. Keep the exact signature, "
                "algorithm, dictionary keys and return type. No examples or explanation.\n"
                + unfence(draft)}]}
    for attempt in range(2):
        body["stream"] = attempt == 0
        conn = http.client.HTTPConnection("127.0.0.1", 18766, timeout=600)
        started = time.monotonic()
        try:
            conn.request("POST", "/v1/chat/completions", json.dumps(body),
                         {"Content-Type": "application/json",
                          "Accept": "text/event-stream" if body["stream"] else "application/json",
                          "User-Agent": "OpenAI/Python 1.68.2"})
            response = conn.getresponse()
            if response.status in (400, 422, 502, 503, 504) and not attempt:
                print("refiner retry", response.status, round(time.monotonic()-started, 2), flush=True)
                continue
            if response.status != 200:
                raise ValueError(f"refiner HTTP {response.status}")
            try:
                answer = completion_text(response)
            except (IndexError, KeyError, TypeError, AttributeError, json.JSONDecodeError):
                raise ValueError("refiner invalid response") from None
        finally:
            conn.close()
        source = unfence(answer) if isinstance(answer, str) else ""
        if not source.strip() or source.strip().upper() in ("YES", "NO", "KEEP", "REJECT"):
            raise ValueError("refiner missing source")
        if source.strip() == unfence(draft).strip():
            return None
        if target.endswith(".py"):
            try:
                tree = ast.parse(source)
            except SyntaxError as exc:
                print("refiner syntax", exc.lineno, len(source.splitlines()), flush=True)
                return None
            if not any(isinstance(n, ast.FunctionDef) and n.name == "handle" for n in tree.body):
                print("refiner missing handle", flush=True)
                return None
        print("refiner changed", len(draft.encode()), len(source.encode()),
              round(time.monotonic()-started, 2), flush=True)
        return source


def execute(args, source, target, baseline, endpoint, desktop=False):
    original = gate(source, baseline, target)
    with worker_directory() as root:
        home = root / "home"
        home.mkdir(0o700)
        config = home / "config.toml"
        config.write_text("[memories]\nuse_memories = false\ngenerate_memories = false\n", encoding="ascii")
        env = worker_env(root) | {"CODEX_HOME": str(home)}
        work = shutil.copytree(source, root / source.name)
        gate(work, original, target)
        green, feedback = verify(work, env)
        if green:
            if args.skip:
                print(source.name, "skipped")
                return
            raise ValueError("already green, use -SkipPassing")
        if args.WorkerCmd:
            worker = Path(args.WorkerCmd).resolve()
            prefix = {".ps1": ["powershell.exe", "-NoProfile", "-File"],
                      ".py": [sys.executable, "-B"]}.get(worker.suffix.lower(), [])
            command = [*prefix, str(worker)]
        elif not desktop:
            codex = shutil.which("codex.exe") or shutil.which("codex")
            if not codex:
                raise ValueError("codex unavailable")
            command = [codex, "exec", "--ephemeral", "-m", args.model, "--skip-git-repo-check",
                       "-C", str(work)]
            settings = {"default_permissions": ":workspace", "approval_policy": "never",
                        "windows.sandbox": "unelevated", "project_doc_max_bytes": 0,
                        "model_reasoning_effort": args.effort, "model_provider": "astra",
                        "model_providers.astra.name": "Astra",
                        "model_providers.astra.base_url": astra_base_url(endpoint),
                        "model_providers.astra.wire_api": "responses",
                        "model_providers.astra.requires_openai_auth": False}
            for key, value in settings.items():
                command.extend(["-c", key + "=" + json.dumps(value)])
            command.append("-")
        def check_home():
            if any((home / item).exists() for item in ("memories", "memories_v2", "AGENTS.override.md")):
                raise ValueError("contaminated worker home")

        for attempt in range(2):
            check_home()
            prompt = "Follow TASK.md. Change only " + target
            if attempt:
                prompt += "\nVerifier stderr: " + feedback
            if desktop:
                task = (work / "TASK.md").read_text("utf8")
                contract = (work / "contract.json").read_text("utf8")
                request = (f"Return only the complete source of {target}, without Markdown. "
                           "Use clear, compact code. No tools or file access. The caller runs verification.\n"
                           f"{task}\ncontract.json follows\n{contract}")
                if attempt:
                    request += "\nPrevious attempt failed: " + feedback
                draft = desktop_source(endpoint, args.model, args.effort, request)
                content = refine_source(draft, target)
                if content is None:
                    feedback = "Revision was incomplete or unchanged. Return complete implementation code."
                    continue
                (work / target).write_bytes(content.encode("utf8"))
            else:
                result = subprocess.run(command, cwd=work, env=env, input=prompt.encode(),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=900)
            check_home()
            after = gate(work, original, target)
            if not desktop and result.returncode:
                # Never forward raw CLI output, which may include the task or environment.
                tags = ("quota exceeded", "rate limit", "unknown variant", "invalid value",
                        "not supported", "unexpected status", "stream disconnected",
                        "permission denied", "sandbox setup failed", "timed out")
                reasons = [t for t in tags if t.encode() in result.stderr.lower()]
                raise ValueError(f"worker failed ({result.returncode}) " + ", ".join(reasons))
            green, feedback = verify(work, env)
            if green:
                if fingerprint(work) != after or fingerprint(source) != original:
                    raise ValueError("bundle drift")
                candidate = root / "candidate"
                candidate.write_bytes((work / target).read_bytes())
                if hashlib.sha256(candidate.read_bytes()).digest() != after[target]:
                    raise ValueError("target drift")
                candidate.replace(source / target)
                print(source.name, "verified")
                return
        raise ValueError("verification failed twice")


def main():
    parser = argparse.ArgumentParser()
    for name in ("BundlesDir", "AliasMap", "Spec"):
        parser.add_argument("--" + name, type=Path)
    for name in ("ProxyUrl", "WorkerCmd", "model", "effort"):
        parser.add_argument("--" + name)
    for name in ("skip", "dry", "probe"):
        parser.add_argument("--" + name, action="store_true")
    args = parser.parse_args()
    endpoint = None
    desktop = False
    if args.probe or not (args.WorkerCmd or args.dry):
        chain = args.model == "gpt-6.3-astra" and not (args.WorkerCmd or args.dry or args.probe)
        endpoint, routes = discover(args.ProxyUrl or ("http://127.0.0.1:8790" if chain else None),
                                    require_middleware=chain)
        desktop = not args.WorkerCmd and any(
            r.get("type") == "codex_profile" and r.get("name") == "desktop"
            and r.get("lane") == "astra_pool" and r.get("model") == args.model for r in routes)
        if chain and (not desktop or endpoint != "http://127.0.0.1:8790"):
            raise ValueError("desktop chain unavailable")
        if args.probe:
            report(endpoint, routes)
            if not args.dry or not args.BundlesDir:
                return
        if not routes:
            raise ValueError("no ready routes")
    if not all((args.Spec, args.AliasMap, args.BundlesDir)):
        parser.error("require -Spec -AliasMap -BundlesDir")
    if args.AliasMap.resolve().is_relative_to(args.BundlesDir.resolve()):
        raise ValueError("map inside bundles")
    plan, aliases = build(read(args.Spec)), read(args.AliasMap)
    if not known_aliases(plan, aliases):
        raise ValueError("alias mismatch")
    wire = wire_plan(plan, aliases)
    with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as reference:
        export_bundles(Path(reference), wire, aliases)
        for slot in wire["order"]:
            source = args.BundlesDir.resolve() / slot
            target = wire["modules"][slot].get("target_file", "worker.py")
            baseline = fingerprint(Path(reference) / slot)
            gate(source, baseline, target)
            if args.dry:
                print(slot, target, args.model, args.effort)
            else:
                execute(args, source, target, baseline, endpoint, desktop)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, http.client.HTTPException, subprocess.TimeoutExpired) as error:
        sys.exit(str(error) if type(error) in (ValueError, RuntimeError) else type(error).__name__)
