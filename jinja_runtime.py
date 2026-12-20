"""Resolve a compatible local proxy without changing either Codex home."""
import http.client
import json
import os
from pathlib import Path
import subprocess
import threading
import time

BUILD = "astra-local-2.3"
LEGACY = "http://127.0.0.1:8787"
_lock = threading.Lock()
_cached = (0, None)


def component(key, name):
    root = Path(__file__).resolve().parent
    config = root / "jinja.local.json"
    local = json.loads(config.read_text(encoding="utf-8-sig")) if config.is_file() else {}
    return Path(os.getenv(key) or local.get(key) or root.parent / name).expanduser().resolve()


def proxy_home():
    return component("SSE_PROXY_HOME", "sse-dev-proxy")


def verified(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        conn.request("GET", "/health/routes")
        res = conn.getresponse()
        if res.status != 200:
            return False
        data = json.loads(res.read(1048576))
        return (not data.get("error") and data.get("build_id") == BUILD and data.get("model") == "gpt-6.3-astra"
                and all(data.get(k) is True for k in ("stateless", "no_downgrade", "worker_isolation"))
                and {"effort", "preflight", "clean_worker", "reservations_v1", "multi_route_v1"} <= set(data["capabilities"])
                and "strict" in data["routing_modes"] and not data["middleware"].get("error"))
    except (OSError, http.client.HTTPException, KeyError, TypeError, ValueError, AttributeError):
        return False
    finally:
        conn.close()


def resolve():
    global _cached
    with _lock:
        if _cached[0] > time.monotonic():
            return _cached[1]
        port = int(os.getenv("JINJA_SIDECAR_PORT", "8788"))
        if port in (8787, 18765, 18766, 18768, 18770, 18779, 62192) or not 1024 <= port <= 65535:
            raise RuntimeError("Choose a non-protected proxy port.")
        if verified(8787):
            return LEGACY
        if not verified(port):
            if port == 8788:
                port = 8789
            if verified(port):
                _cached = (time.monotonic()+15, f"http://127.0.0.1:{port}")
                return _cached[1]
            # Leave older running builds alone when both original sidecar ports are occupied.
            if port == 8789 and not os.getenv("JINJA_SIDECAR_PORT"):
                port = 8790
                if verified(port):
                    _cached = (time.monotonic()+15, f"http://127.0.0.1:{port}")
                    return _cached[1]
            repo = proxy_home()
            exe = repo / ".venv/Scripts/python.exe"
            if not exe.is_file() or not (repo / "config.local.yaml").is_file():
                raise RuntimeError("Updated local proxy installation unavailable.")
            proc = subprocess.Popen(
                [str(exe), "-m", "sse_dev_proxy", "--config", "config.local.yaml",
                 "--host", "127.0.0.1", "--port", str(port)],
                cwd=repo, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW)
            for _ in range(75):
                time.sleep(.2)
                if verified(port):
                    break
                if proc.poll() is not None:
                    raise RuntimeError("Updated proxy unavailable. Check the configured loopback port.")
            else:
                raise RuntimeError("Local proxy failed health verification.")
        _cached = (time.monotonic()+15, f"http://127.0.0.1:{port}")
        return _cached[1]
