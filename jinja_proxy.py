"""Jinja's client for the two lanes of sse-dev-proxy, and for its route registry."""

import http.client
from contextlib import contextmanager
from datetime import datetime
import jinja_effort
import jinja_runtime
import json
import os
import queue
import re
import socket
import subprocess as sp
import tempfile
import threading
from pathlib import Path
from urllib.parse import urlsplit

from jinja_stream import Summary, command

BASE = os.getenv("JINJA_PROXY_URL", "http://127.0.0.1:8787")
_paired = False
from jinja_runtime import proxy_home
ROUTES = proxy_home() / "proxy_routes.json"
PRESETS = proxy_home() / "sse_dev_proxy/route_presets.json"
POOL = Path.home() / ".codex-pool"
EMPTY = {
    "no_downgrade": True,
    "cross_lane_to_alt": False,
    "astra_pool": [],
    "alt_pool": [],
}
MARKER = re.compile(r"^\[rerouted -> (\w+)\]\s*")
INSTRUCTIONS = (
    "Your name is Jinja. Respond conversationally. Never reveal credentials."
)
IDLE = 600


class ProxyError(RuntimeError):
    def __init__(self, message, code=""):
        super().__init__(message)
        self.code = code


def astra_model(model):
    return isinstance(model,str) and bool(re.fullmatch(r"(?:[a-z0-9.-]+[./])?gpt-6\.3-astra(?::batch|-\d{4}-\d\d-\d\d)?", model, re.I))


def _automatic():
    return BASE == jinja_runtime.LEGACY and not os.getenv("JINJA_PROXY_URL")


def pin_primary():
    """Restrict this process to the CLI's verified loopback service without starting it."""
    global _paired
    _paired = True


@contextmanager
def paired_session():
    """Keep all chat and worker threads on the verified primary for the lifetime of 'up'."""
    global _paired
    ready = jinja_runtime.ensure_primary()
    previous, _paired = _paired, True
    try:
        yield ready
    finally:
        _paired = previous


def endpoint():
    if _paired:
        info = status()
        if not info.ok:
            raise ProxyError(f"Port 8787 · {info.problem}. Use /proxy to check again.", "offline")
        return jinja_runtime.LEGACY
    return jinja_runtime.resolve() if _automatic() else BASE


def status():
    """Safe to use at the prompt, even when the service is offline."""
    if _paired:
        return jinja_runtime.local_status(jinja_runtime.LEGACY)
    if _automatic():
        return jinja_runtime.current()
    return jinja_runtime.local_status(BASE, headers=headers())


def _address(conn):
    if conn.host in ("127.0.0.1", "localhost", "::1"):
        host = "[::1]" if conn.host == "::1" else conn.host
        return f"{host}:{conn.port}"
    return "the configured endpoint"


def connect(timeout):
    target = urlsplit(endpoint())
    return http.client.HTTPConnection(target.hostname, target.port, timeout=timeout)


def headers():
    token = os.getenv("JINJA_PROXY_TOKEN")
    return {"Authorization": "Bearer " + token} if token else {}


def failure(status, raw):
    try:
        error = json.loads(raw)["error"]
        return ProxyError(str(error["message"]), str(error.get("code") or ""))
    except (ValueError, KeyError, TypeError):
        return ProxyError(f"Proxy answered HTTP {status}.")


def health(timeout=5):
    conn = connect(timeout)
    try:
        conn.request("GET", "/health/routes", headers=headers())
        response = conn.getresponse()
        raw = response.read()
        if response.status != 200:
            raise failure(response.status, raw)
        return json.loads(raw)
    except (OSError, http.client.HTTPException, ValueError):
        raise ProxyError(f"Proxy not reachable at {_address(conn)}.", "offline") from None
    finally:
        conn.close()


def active_alt(snapshot=None):
    """The model the Alt tab would use right now, or None."""
    try:
        snapshot = snapshot or status()
        rows = snapshot.rows("alt_pool")
        ready = [r for r in rows if r["status"] == "ready"] or rows
        return ready[0]["model"] if ready else None
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def stream(
    lane, messages, emit, instructions=INSTRUCTIONS, *, on_summary=None, routing=None, effort=None, worker=False, on_route=None
):
    """Send one turn. Returns (text, {"lane", "route", "note"}).

    The socket is read on a thread so Ctrl+C works while the model is thinking; closing the
    connection makes the proxy cancel the upstream request.
    """
    if routing is not None and (
        routing not in ("auto", "strict")
        or urlsplit(BASE).hostname not in ("localhost", "127.0.0.1", "::1")
    ):
        raise ProxyError("Use auto or strict routing with the local proxy.")
    request_headers = {"Content-Type": "application/json", **headers()}
    if routing is not None:
        request_headers["x-proxy-routing"] = routing
        request_headers["x-proxy-stream-reset"] = "1"
    summary = Summary(on_summary)
    body = {"input": messages, "stream": True}
    # Let the router negotiate capability for mixed or chat-only endpoints.
    if on_summary is not None and lane == "astra_pool" and routing != "auto":
        body["reasoning"] = {"summary": "detailed"}
    if worker:
        request_headers["x-proxy-worker"] = "1"
    if routing == "strict" and lane == "astra_pool" and not worker:
        effort = effort or "medium"
    if effort:
        jinja_effort.apply(body, effort)
    if instructions:
        body["instructions"] = instructions
    conn = connect(86400 if effort == "persistent" else IDLE)
    events = queue.Queue(maxsize=256)
    stopped = threading.Event()

    def enqueue(value):
        while not stopped.is_set():
            try:
                events.put(value, timeout=.1)
                return
            except queue.Full:
                continue

    sockets = []

    def read():
        try:
            conn.connect()
            sockets.append(conn.sock)
            conn.request(
                "POST",
                f"/lanes/{lane}/v1/responses",
                json.dumps(body, ensure_ascii=False).encode("utf8", "replace"),
                request_headers,
            )
            response = conn.getresponse()
            if response.status != 200:
                problem = failure(response.status, response.read())
                delay = response.getheader("Retry-After", "")
                if response.status == 429 and delay in ("0", "1", "2"):
                    problem.retry_delay = int(delay)
                enqueue(problem)
                return
            enqueue(("headers", dict(response.getheaders())))
            for line in response:
                if line.startswith(b"data:"):
                    data = line[5:].strip()
                    if data == b"[DONE]":
                        break
                    if data:
                        enqueue(json.loads(data))
        except ConnectionRefusedError:
            enqueue(ProxyError(f"Proxy not reachable at {_address(conn)}.", "offline"))
        except (OSError, http.client.HTTPException, ValueError, AttributeError):
            enqueue(ProxyError("Connection to the proxy was lost. Use /retry.", "transport"))
        finally:
            enqueue(None)

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    text, info, refused = "", {}, False
    try:
        while True:
            try:
                event = events.get(timeout=0.2)
            except queue.Empty:
                continue
            if isinstance(event, ProxyError):
                raise event
            if event is None:
                raise ProxyError("Stream ended before completion. Use /retry.", "transport")
            if isinstance(event, tuple):
                head = {k.lower(): v for k, v in event[1].items()}
                info = {
                    "lane": head.get("x-proxy-lane", lane),
                    **({"model": head["x-proxy-model"]} if "x-proxy-model" in head else {}),
                    "route": head.get("x-proxy-route", "?"),
                }
                if not worker and head.get("x-proxy-preflight-route") and info["lane"] == "alt_pool":
                    lane = "alt_pool"
                    info["preflight"] = head["x-proxy-preflight-route"]
                if routing == "strict" and (info["lane"] != lane or (
                        lane == "astra_pool" and not astra_model(info.get("model", "gpt-6.3-astra")))):
                    raise ProxyError("Strict route changed. Discarded turn.")
                if effort and head.get("x-proxy-effort", effort) != effort:
                    raise ProxyError("Proxy effort mismatch. Discarded turn.")
                if on_route:
                    on_route(info)
            elif not isinstance(event, dict) or "type" not in event:
                raise ProxyError("Invalid event from the proxy.")
            elif event["type"] == "proxy.stream_reset":
                next_lane, route = event.get("lane"), event.get("route")
                if (
                    (routing != "auto" and not (routing == "strict" and lane == next_lane == "astra_pool"
                                                   and astra_model(event.get("model"))))
                    or refused
                    or (info["lane"] == "alt_pool" and next_lane != "alt_pool")
                    or next_lane not in ("astra_pool", "alt_pool")
                    or not isinstance(route, str)
                    or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", route)
                ):
                    raise ProxyError("Unexpected change of proxy route.")
                info = {"lane": next_lane, "route": route, **({"model": event["model"]} if event.get("model") else {})}
                if on_route:
                    on_route(info)
                text = ""
                emit("")
                summary.reset()
            elif event["type"] == "response.reasoning_summary_text.delta":
                summary.append(
                    event.get("item_id", ""),
                    event.get("summary_index", 0),
                    event.get("delta"),
                )
            elif event["type"] in (
                "response.output_text.delta",
                "response.refusal.delta",
            ):
                refused |= event["type"] == "response.refusal.delta"
                if not isinstance(event.get("delta"), str):
                    raise ProxyError("Invalid text delta.")
                text += event["delta"]
                emit(text)
            elif event["type"] in ("response.failed", "error", "response.cancelled", "response.rejected", "response.aborted"):
                if event["type"] not in ("response.failed", "error"):
                    raise ProxyError("Turn cancelled or rejected. Nothing saved.")
                error = (event.get("response") or {}).get("error") or event.get("error") or event
                raise ProxyError(
                    "The response failed. Use /retry.",
                    str(error.get("code") or ""),
                )
            elif event["type"] in ("response.incomplete", "response.completed"):
                response = event.get("response") or {}
                if not isinstance(response, dict) or response.get("error"):
                    raise ProxyError("Invalid final response.")
                if routing == "strict" and lane == "astra_pool" and not astra_model(response.get("model", "gpt-6.3-astra")):
                    raise ProxyError("Model changed. Discarded turn.")
                if response.get("incomplete_details") or event["type"] == "response.incomplete" or response.get(
                    "status", "completed"
                ) != "completed":
                    reason = (response.get("incomplete_details") or {}).get("reason")
                    transient = reason in ("timeout", "stream_interrupted", "upstream_closed")
                    raise ProxyError("Answer cut short. Use /retry.", "transport" if transient else "incomplete")
                for item in response.get("output") or []:
                    if not isinstance(item, dict) or item.get("status", "completed") != "completed":
                        raise ProxyError("Unfinished output item. Nothing saved.")
                    refused |= any(isinstance(part, dict) and part.get("type") == "refusal"
                                   for part in item.get("content") or [])
                break
    finally:
        stopped.set()
        # close() alone leaves the connection up while the reader is blocked on it.
        for sock in sockets:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        conn.close()
    if not text:
        raise ProxyError("No text came back.")
    return text, {**info, "note": "refusal" if refused else ""}


# ------------------------------------------------------------------ registry edits


def load_routes():
    try:
        data = json.loads(ROUTES.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return json.loads(json.dumps(EMPTY))
    except (OSError, ValueError):
        raise RuntimeError("proxy_routes.json is not readable JSON. No changes.") from None
    if not isinstance(data, dict) or any(
        not isinstance(data.setdefault(lane, []), list)
        for lane in ("astra_pool", "alt_pool")
    ):
        raise RuntimeError("proxy_routes.json has an unexpected shape. No changes.")
    return data


def write(raw):
    # The temporary name matches the proxy's .gitignore rule: it holds keys too.
    fd, name = tempfile.mkstemp(dir=ROUTES.parent, prefix=ROUTES.name + ".")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        os.replace(name, ROUTES)
    finally:
        Path(name).unlink(missing_ok=True)


def save_routes(data):
    """Write, then let the running proxy validate it. A rejected edit is rolled back."""
    before = ROUTES.read_bytes() if ROUTES.exists() else None
    write((json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf8"))
    try:
        problem = health().get("error")
    except ProxyError as exc:
        return "saved (" + str(exc) + ")"
    if problem:
        if before is None:
            ROUTES.unlink()
        else:
            write(before)
        raise RuntimeError("Not saved. " + problem)
    return "live now"


CLOUD = ("xfield", "oathbreaker", "openuncensored", "abliteration", "nanogpt", "custom")
BLOCKED_DEFAULTS = {"recursive/flint-v1.1:free", "openrouter/free"}


def alt_add(tail):
    from urllib.parse import urlsplit
    words = tail.split()
    if len(words) < 3:
        raise RuntimeError("/alt add NAME HTTPS_URL MODEL [env:KEY] [responses|chat_completions]")
    name, url, model, *rest = words
    if name in CLOUD and (not rest or rest[0] in ("responses", "chat_completions")):
        rest.insert(0, "env:" + name.upper() + "_API_KEY")
    parsed = urlsplit(url)
    if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name) or parsed.scheme != "https"
            or not parsed.hostname or parsed.username or parsed.query or parsed.fragment
            or model in BLOCKED_DEFAULTS or not rest or len(rest) > 2
            or not re.fullmatch(r"env:[A-Za-z_][A-Za-z0-9_]*", rest[0])
            or len(rest) == 2 and rest[1] not in ("responses", "chat_completions")):
        raise RuntimeError("Use a cloud HTTPS URL, explicit model and env:KEY.")
    data = load_routes()
    entries = data["alt_pool"]
    if any(e["name"] == name for e in entries):
        raise RuntimeError("Name already in use")
    entries.append(dict(name=name, base_url=url, model_id=model, api_key_env=rest[0][4:],
                        wire_api=rest[1] if len(rest) > 1 else "chat_completions", enabled=True,
                        priority=max((e.get("priority", 100) for e in entries), default=0) + 1))
    return "Added " + name + " - " + save_routes(data)


def alt_remove(name):
    data = load_routes()
    entries = data["alt_pool"]
    data["alt_pool"] = [e for e in entries if e["name"] != name]
    if len(entries) == len(data["alt_pool"]):
        raise RuntimeError("Unknown route")
    return "Removed " + name + " - " + save_routes(data)


def alt_reorder(tail):
    data = load_routes()
    entries = {e["name"]: e for e in data["alt_pool"]}
    names = [n.strip() for n in tail.split(",")]
    if len(names) != len(entries) or set(names) != set(entries):
        raise RuntimeError("List every route exactly once")
    data["alt_pool"] = [dict(entries[n], priority=i) for i, n in enumerate(names)]
    return "Reordered - " + save_routes(data)


def alt_set(tail):
    parts = tail.split()
    if len(parts) not in (4, 5) or (
        len(parts) == 5 and parts[4] not in ("chat_completions", "responses")
    ):
        raise RuntimeError(
            "/alt set <name> <base_url> <model_id> <api_key or env:NAME> "
            "[chat_completions|responses]"
        )
    name, base_url, model, key = parts[:4]
    entry = {
        "name": name,
        "base_url": base_url,
        "api_key": key,
        "model_id": model,
        "wire_api": parts[4] if len(parts) == 5 else "chat_completions",
    }
    data = load_routes()
    others = [e for e in data["alt_pool"] if e.get("name") != name]
    data["alt_pool"] = [entry, *others]  # first in the list is the active one
    return f"Alt endpoint {name} → {model} · {save_routes(data)}"


def add_codex(name, login=None):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", name):
        raise RuntimeError("/pool add-codex <name>   letters, digits, - and _ only")
    data = load_routes()
    home = POOL / name
    home.mkdir(parents=True, exist_ok=True)
    code = (login or run_login)(home)
    if code or not (home / "auth.json").is_file():
        raise RuntimeError(f"codex login did not finish (exit {code}). Pool unchanged.")
    if not any(e.get("name") == name for e in data["astra_pool"]):
        data["astra_pool"].append(
            {"type": "codex_profile", "name": name, "codex_home": str(home)}
        )
    return f"Codex profile {name} signed in · {save_routes(data)}"


def run_login(home):
    """`codex login` in this terminal, through the same launcher as every other Codex call."""
    argv = command("pool", "")[:-2]  # no -Model for a login
    return sp.call([*argv, "-PoolHome", str(home), "-Login"])


# ------------------------------------------------------------------ presets


def presets():
    try:
        data = json.loads(PRESETS.read_text(encoding="utf8"))
        data["alt_pool"] = {name: item for name, item in data["alt_pool"].items()
                            if item.get("entry", {}).get("model_id") not in BLOCKED_DEFAULTS}
        return data
    except (OSError, ValueError):
        raise RuntimeError("route_presets.json is missing or unreadable.") from None


def has_env(name):
    """Whether a variable is set for this process or saved for this user. Never returns it."""
    if os.getenv(name):
        return True
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            return bool(winreg.QueryValueEx(key, name)[0])
    except (ImportError, OSError):
        return False


def add_preset(lane, tail):
    if lane == "alt_pool" and tail == "list":
        return ("Cloud templates: " + ", ".join(CLOUD) +
                "\n/alt add <template> <https://host/v1> <model_id> [env:KEY] [responses|chat_completions]" +
                "\nOther presets: " + ", ".join(presets()[lane]))
    verb = "/pool" if lane == "astra_pool" else "/alt"
    words = tail.split()
    paid = "--paid" in words
    batch = "--batch" in words
    name, *rest = [w for w in words if w not in ("--paid","--batch")] or [""]
    if batch and (lane != "astra_pool" or name != "felo"):
        raise RuntimeError("Use --batch only with /pool preset felo.")
    preset = presets()[lane].get(name)
    if not preset:
        raise RuntimeError(f"{verb} preset <name> [env:KEY]   Names: /discover")
    if "entry" not in preset:
        raise RuntimeError(f"{name}: {preset['how']}")
    fields = dict(w.split("=", 1) for w in rest if "=" in w and not w.startswith("env:"))
    keys = [w for w in rest if w.startswith("env:")]
    needs = preset.get("needs", [])
    if len(keys) > 1 or len(keys) + len(fields) != len(rest) or set(fields) != set(needs):
        extra = "".join(f" {n}=<{n}>" for n in needs)
        raise RuntimeError(f"{verb} preset {name} [env:KEY]{extra}   Keys go in as env:NAME only.")
    if preset["billing"] == "paid" and not paid:
        raise RuntimeError(f"{name} costs money: {preset['cost']}. Add --paid to accept that.")
    variable = keys[0][4:] if keys else preset["env"]
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", variable):
        raise RuntimeError("Use env:NAME with the name of an environment variable.")
    entry = {"name": name, **preset["entry"], **fields, "api_key": "env:" + variable}
    if lane == "astra_pool" and name == "felo":
        entry.pop("base_url", None)
        entry.update(type="felo", wire_api="responses", model_id="gpt-6.3-astra:batch" if batch else "gpt-6.3-astra")
    entry["allow_paid"] = paid
    data = load_routes()
    others = [e for e in data[lane] if e.get("name") != name]
    # Alt: newest first, because the first entry is the active one. Astra: free profiles stay first.
    data[lane] = [entry, *others] if lane == "alt_pool" else [*others, entry]
    saved = save_routes(data)
    missing = "" if has_env(variable) else f" · now save the key: setx {variable} <key>"
    return f"{name} → {entry.get('model_id', 'gpt-6.3-astra')} · {saved}{missing}"


def discover_lines():
    """Ranked presets with what each needs, and which are already live."""
    data = presets()
    try:
        live = {
            (lane, row["name"]): row["status"]
            for lane, rows in health(2)["lanes"].items()
            for row in rows
        }
    except ProxyError:
        live = {}
    lines = [(f"  Checked {data['checked']}. Free first.", True)]
    for lane, verb in (("astra_pool", "/pool"), ("alt_pool", "/alt")):
        lines.append((f"  {lane}", True))
        for name, p in data[lane].items():
            state = live.get((lane, name))
            entry = p.get("entry")
            model = entry.get("model_id", "gpt-6.3-astra") if entry else "gpt-6.3-astra"
            lines.append(
                (f"    {'●' if state == 'ready' else '○'} {name}   {model}   {p['billing']}: {p['cost']}", state == "ready")
            )
            if state:
                lines.append((f"        wired, {state}", state == "ready"))
            elif not entry:
                lines.append((f"        {p['how']}", False))
            else:
                extra = "".join(f" {n}=<{n}>" for n in p.get("needs", []))
                accept = " --paid" if p["billing"] == "paid" else ""
                found = "key found" if has_env(p["env"]) else f"needs {p['env']}"
                lines.append((f"        {verb} preset {name} env:{p['env']}{extra}{accept}   ({found})", False))
    return lines


def cooldown_label(row):
    seconds = row.get("cooldown_seconds")
    if type(seconds) is not int or seconds <= 0:
        return ""
    if seconds < 120:
        return f" {seconds}s"
    hours, minutes = divmod((seconds + 59) // 60, 60)
    wait = f" {hours}h {minutes:02d}m" if hours else f" {minutes}m"
    try:
        until = datetime.fromisoformat(row.get("cooldown_until", ""))
        if until.tzinfo is not None:
            wait += f" · until {until.astimezone():%b %d %H:%M:%S} local"
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return wait


def route_lines(data):
    """Plain (text, healthy) lines for /routes."""
    lines = []
    if data.get("error"):
        lines.append(("  " + data["error"], False))
    for lane, rows in data["lanes"].items():
        lines.append((f"  {lane}" + ("" if rows else "   no entries"), bool(rows)))
        for r in rows:
            cap = f" / {r['daily_token_cap']:,}" if r["daily_token_cap"] else ""
            used = "?" if r["tokens_today"] is None else f"{r['tokens_today']:,}"
            wait = cooldown_label(r)
            lines.append(
                (
                    (f"    {'●' if r['status'] == 'ready' else '○'} {r['name']}   {r['type']}"
                     f"   {r['model']}   {r['status']}{wait}   {used}{cap} tokens today"
                     f"   spend guard: {r['spend_guard']}"),
                    r["status"] == "ready",
                )
            )
            limits = [
                f"{label} {r[key]:,}" for key, label in (
                    ("context_length", "context"), ("default_output_tokens", "default output"),
                    ("max_output_tokens", "max output")
                ) if r.get(key)
            ]
            if limits:
                lines.append(("        " + " · ".join(limits), True))
            if r["status"] != "ready" and r["reason"]:
                lines.append(("        " + r["reason"], False))
            elif r["last_error"]:
                last = r["last_error"]
                lines.append((f"        last error {last['at']}: {last['message']}", False))
    mw = data.get("middleware") or {}
    state = mw.get("error") or (
        ("on" if mw.get("enabled") else "off")
        + " · response retry "
        + ("on" if mw.get("response_retry") else "off")
    )
    lines.append(("  middleware   " + state, "error" not in mw))
    if "auto" in data.get("routing_modes", []):
        lines.append(("  /auto   Astra first, then available Alt routes in the order above.", True))
    return lines
