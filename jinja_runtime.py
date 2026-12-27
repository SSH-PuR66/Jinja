"""Discover Jinja's local service. Only an explicit 'up' can start port 8787."""
from dataclasses import dataclass
import http.client
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from urllib.parse import urlsplit

import psutil

BUILD = "astra-local-2.3"
LEGACY = "http://127.0.0.1:8787"
PRIMARY = 8787
PROTECTED = {18765, 18766, 18768, 18770, 18779, 62192}
REQUIRED = {"effort", "preflight", "clean_worker", "reservations_v1", "multi_route_v1"}
STATUS_PATH = "/lanes/local/status"
_lock = threading.Lock()
_cached = (0, None)


def component(key, name):
    root = Path(__file__).resolve().parent
    config = root / "jinja.local.json"
    local = json.loads(config.read_text(encoding="utf-8-sig")) if config.is_file() else {}
    bundled = root / name
    default = bundled if (bundled / "pyproject.toml").is_file() else root.parent / name
    return Path(os.getenv(key) or local.get(key) or default).expanduser().resolve()


def proxy_home():
    return component("SSE_PROXY_HOME", "sse-dev-proxy")


@dataclass(frozen=True)
class Status:
    url: str
    problem: str
    data: dict | None = None
    latency_ms: int = 0

    @property
    def ok(self):
        return not self.problem

    def rows(self, lane):
        return self.data["lanes"][lane] if self.ok else []


def _problem(data):
    if not isinstance(data, dict) or data.get("service") != "sse-dev-proxy":
        return "Unrecognized service"
    if data.get("header_policy_ok") is not True:
        return "Outbound header policy mismatch"
    if data.get("error"):
        return "Route registry unavailable"
    if not isinstance(data.get("middleware"), dict) or data["middleware"].get("error"):
        return "Middleware settings unavailable"
    if (data.get("build_id") != BUILD or data.get("model") != "gpt-6.3-astra"
            or not all(data.get(k) is True for k in ("stateless", "no_downgrade", "worker_isolation"))
            or not isinstance(data.get("capabilities"), list) or not REQUIRED.issubset(data["capabilities"])
            or not isinstance(data.get("routing_modes"), list) or "strict" not in data["routing_modes"]):
        return "Incompatible proxy build or routing mode"
    for lane in ("astra_pool", "alt_pool"):
        rows = data.get("lanes", {}).get(lane)
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and isinstance(row.get("model"), str)
            and row.get("status") in ("ready", "unchecked", "cooldown", "unconfigured") for row in rows
        ):
            return "Invalid proxy status"
    return ""


def local_status(url, *, headers=None, timeout=0.7):
    """Read only the local summary. Never forward, follow a redirect or echo server errors."""
    try:
        target = urlsplit(url)
        if (target.scheme != "http" or target.hostname not in ("127.0.0.1", "localhost", "::1")
                or target.username is not None or target.path not in ("", "/") or target.query or target.fragment
                or not target.port or target.port in PROTECTED):
            raise ValueError
    except ValueError:
        return Status("Configured endpoint", "Local status unavailable for this URL")
    start = time.monotonic()
    conn = http.client.HTTPConnection(target.hostname, target.port, timeout=timeout)
    try:
        conn.request("GET", STATUS_PATH, headers=headers or {})
        res = conn.getresponse()
        if res.status == 401:
            return Status(url, "Local authentication required")
        if res.status != 200:
            return Status(url, f"Local status unavailable (HTTP {res.status})")
        raw = res.read(65537)
        if len(raw) > 65536:
            raise ValueError
        data = json.loads(raw)
        problem = _problem(data)
        return Status(url, problem, None if problem else data, round((time.monotonic() - start) * 1000))
    except (OSError, http.client.HTTPException):
        return Status(url, "Proxy unavailable")
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return Status(url, "Invalid proxy status")
    finally:
        conn.close()


def _ports():
    raw = os.getenv("JINJA_SIDECAR_PORT")
    if not raw:
        return (PRIMARY, 8788, 8789, 8790)
    try:
        port = int(raw)
    except ValueError:
        raise RuntimeError("Invalid JINJA_SIDECAR_PORT.") from None
    if port in PROTECTED or port == PRIMARY or not 1024 <= port <= 65535:
        raise RuntimeError("Choose a non-protected proxy port.")
    return (PRIMARY, port)


def _listeners():
    # Include IPv6 and non-loopback bindings. Never replace an existing listener.
    try:
        return {c.laddr.port for c in psutil.net_connections(kind="tcp") if c.status == psutil.CONN_LISTEN}
    except (OSError, psutil.Error):
        raise RuntimeError("Unable to check local listeners. No proxy started.") from None


def _url(port):
    return f"http://127.0.0.1:{port}"


def _preferred():
    ports = _ports()
    # Cache only discovery order. A new process can take a port before the next turn.
    if _cached[0] > time.monotonic() and _cached[1]:
        last = urlsplit(_cached[1]).port
        if last in ports:
            return (last, *(port for port in ports if port != last))
    return ports


def verified(port):
    return port not in PROTECTED and port in _listeners() and local_status(_url(port)).ok


def current():
    """Find the service used by this terminal without ever starting a process."""
    active = _listeners()
    primary = Status(LEGACY, "Offline")
    for port in _preferred():
        if port in active:
            result = local_status(_url(port))
            if result.ok:
                return result
            if port == PRIMARY:
                primary = result
    return primary


def _start(port):
    repo = proxy_home()
    exe = repo / ".venv/Scripts/python.exe"
    if not exe.is_file() or not (repo / "config.local.yaml").is_file():
        raise RuntimeError("Local proxy installation or config.local.yaml is missing.")
    if port in PROTECTED or port in _listeners():
        raise RuntimeError(f"Port {port} is in use or protected. No proxy started.")
    options = {}
    if repo.parent == Path(__file__).resolve().parent:
        # A bundled checkout lives under Jinja. The shared middleware file is
        # in the parent folder, unlike the sibling layout of older installs.
        options["env"] = os.environ.copy()
        options["env"].setdefault("JINJA_MIDDLEWARE_PATH", str(repo.parent / "jinja_middleware.json"))
    try:
        proc = subprocess.Popen(
            [str(exe), "-m", "sse_dev_proxy", "--jinja", "--config", "config.local.yaml",
             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **options)
    except OSError:
        raise RuntimeError("Could not launch the local proxy Python environment.") from None
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        time.sleep(.2)
        if port in _listeners():
            status = local_status(_url(port))
            if status.ok:
                return status
            if status.problem != "Proxy unavailable":
                raise RuntimeError(f"Port {port} · {status.problem}. Listener left in place.")
        code = proc.poll()
        if code is not None:
            raise RuntimeError(f"Proxy exited with code {code}. Check local config and outbound header policy.")
    raise RuntimeError(f"Startup timed out on port {port}. Run jinja status to check again.")


def ensure_primary():
    """Explicit combined launch. Never silently substitute another port for the CLI."""
    global _cached
    if os.getenv("JINJA_PROXY_URL", LEGACY).rstrip("/") != LEGACY:
        raise RuntimeError("JINJA_PROXY_URL selects another service. Use jinja to keep that endpoint.")
    with _lock:
        running = PRIMARY in _listeners()
        status = local_status(LEGACY) if running else _start(PRIMARY)
        if not status.ok:
            raise RuntimeError(f"Port {PRIMARY} · {status.problem}. Existing listener left in place.")
        _cached = (time.monotonic() + 15, LEGACY)
        return status, not running


def resolve():
    global _cached
    with _lock:
        ports = _ports()
        for port in _preferred():
            if verified(port):
                _cached = (time.monotonic() + 15, _url(port))
                return _cached[1]
        active = _listeners()
        for port in ports[1:]:
            if port not in active:
                _cached = (time.monotonic() + 15, _start(port).url)
                return _cached[1]
        raise RuntimeError("No compatible proxy or free sidecar port. Run jinja status or jinja up.")
