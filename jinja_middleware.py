"""Load a single consistent snapshot per turn. No imports of user code."""

import json
import os
import re
import shlex
import tempfile
from pathlib import Path

CONFIG = Path(__file__).with_name("jinja_middleware.json")
from jinja_runtime import proxy_home
PROXY = proxy_home() / "config.local.yaml"
DEFAULTS = {
    "enabled": True,
    "apply_lanes": ["astra_pool", "alt_pool"],
    "system_preamble": "",
    "context_suffix": "",
    "strip_history_headers": True,
    "case_insensitive": True,
    "preflight_routes": [],
    "outbound_replace": [],
    "inbound_replace": [],
    "extra_codex_args": [],
    "context_hygiene": {
        "enabled": False, "drop_empty_assistant": True,
        "drop_incomplete_assistant": True, "prune_patterns": [],
    },
    "response_retry": {
        "buffer_chars": 320,
        "early_flush": True,
        "trigger_events": ["response.refusal.delta", "response.refusal.done",
                           "response.incomplete", "response.failed", "error"],
        "enabled": False,
        "target_lane": "alt_pool",
        "send_original_unmodified": True,
        "inspect_chars": 400,
        "match_patterns": [],
    },
}


def merge(defaults, data):
    """Missing keys get defaults, so files written before a key existed still load."""
    if not isinstance(data, dict) or not set(data) <= set(defaults):
        raise ValueError
    out = json.loads(json.dumps(defaults)) | data
    if any(type(out[k]) is not type(v) for k, v in defaults.items()):
        raise ValueError
    return out


def atomic(path, text):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8", newline="") as f:
            f.write(text)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


FEATURES = ("shell_snapshot", "multi_agent", "apps", "web_search_request")
CODEX_ARGS = {
    "--enable": FEATURES,
    "--disable": FEATURES,
    "-c": ("memories.use_memories=false", "memories.generate_memories=false"),
}


def load():
    try:
        if not CONFIG.exists():
            with CONFIG.open("x", encoding="utf8") as f:
                json.dump(DEFAULTS, f, indent=2)
        return check(json.loads(CONFIG.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError):
        raise RuntimeError("Invalid jinja_middleware.json. Nothing sent.") from None


def check(data):
    """The complete, validated settings, or RuntimeError."""
    try:
        data = merge(DEFAULTS, data)
        retry = merge(DEFAULTS["response_retry"], data["response_retry"])
        if "inspect_chars" in data["response_retry"] and "buffer_chars" not in data["response_retry"]:
            retry["buffer_chars"] = retry["inspect_chars"]
            retry["early_flush"] = False
        data["response_retry"] = retry
        hygiene = merge(DEFAULTS["context_hygiene"], data["context_hygiene"])
        data["context_hygiene"] = hygiene
        if not 1 <= retry["buffer_chars"] <= 100000 or not all(
            isinstance(event, str) and event for event in retry["trigger_events"]
        ):
            raise ValueError
        for pattern in hygiene["prune_patterns"] + retry["match_patterns"]:
            if not isinstance(pattern, str):
                raise ValueError
            re.compile(pattern, re.I)
        if (not 1 <= retry["inspect_chars"] <= 100000 or
                any(lane not in ("astra_pool", "alt_pool") for lane in data["apply_lanes"])):
            raise ValueError
        if retry["target_lane"] != "alt_pool":
            raise ValueError
        for rule in data["preflight_routes"]:
            if (not isinstance(rule, dict) or set(rule) - {"pattern","action","name","target_lane","send_original_unmodified"} or
                    "pattern" not in rule or rule.get("action","reject") not in ("route","reject") or
                    rule.get("target_lane","alt_pool") != "alt_pool" or
                    (rule.get("action") == "route" and not rule.get("target_lane")) or
                    not isinstance(rule.get("name","preflight"),str) or
                    not re.fullmatch(r"[A-Za-z0-9._-]{1,64}",rule.get("name","preflight")) or
                    type(rule.get("send_original_unmodified",True)) is not bool or
                    not isinstance(rule["pattern"], str) or not 1 <= len(rule["pattern"]) <= 512):
                raise ValueError
            re.compile(rule["pattern"])
        for pattern in retry["match_patterns"]:
            re.compile(pattern)
        for pair in data["outbound_replace"] + data["inbound_replace"]:
            if (
                not isinstance(pair, dict)
                or not {"from", "to"} <= set(pair) <= {"from", "to", "regex"}
                or not isinstance(pair["from"], str)
                or not isinstance(pair["to"], str)
                or type(pair.get("regex", False)) is not bool
            ):
                raise ValueError
            if pair.get("regex") and pair["from"] and re.search(pair["from"], ""):
                raise ValueError
        args = data["extra_codex_args"]
        if len(args) % 2 or any(
            args[i + 1] not in CODEX_ARGS.get(args[i], ())
            for i in range(0, len(args), 2)
        ):
            raise ValueError
        return data
    except (OSError, ValueError, TypeError, re.error):
        raise RuntimeError(
            "Invalid jinja_middleware.json or unsupported CLI flags. Nothing sent."
        ) from None


def transform(text, cfg, outgoing):
    if not cfg["enabled"]:
        return text
    for pair in cfg["outbound_replace" if outgoing else "inbound_replace"]:
        if not pair["from"]:
            continue
        regex = pair.get("regex", False)
        text = re.sub(
            pair["from"] if regex else re.escape(pair["from"]),
            pair["to"] if regex else lambda m, to=pair["to"]: to,
            text,
            flags=re.IGNORECASE if cfg["case_insensitive"] else 0,
        )
        if len(text) > 4_000_000:
            raise RuntimeError("Middleware output too large.")
    if outgoing and cfg["system_preamble"]:
        text = cfg["system_preamble"] + "\n\n" + text
    if outgoing and cfg["context_suffix"]:
        text += "\n\n" + cfg["context_suffix"]
    return text


def sync_proxy(data):
    import yaml

    if any(pair.get("regex") for pair in data["outbound_replace"]):
        raise RuntimeError("sync-proxy handles literal rules only. No changes.")

    try:
        original = PROXY.read_bytes().decode("utf8")
        root = yaml.compose(original, Loader=yaml.SafeLoader)

        def field(node, name):
            return next(v for k, v in node.value if k.value == name)

        node = field(field(root, "request_body_transforms"), "string_replacements")
        if not isinstance(node, yaml.SequenceNode):
            raise TypeError
        a, b = node.start_mark.index, node.end_mark.index
        tag = " # jinja-managed"
        if node.value and not original[b:].startswith(tag):
            raise RuntimeError("Existing non-Jinja proxy rules preserved. No changes.")
        if original[b:].startswith(tag):
            b += len(tag)
        pairs = (
            [
                {"find": x["from"], "replace": x["to"]}
                for x in data["outbound_replace"]
                if x["from"]
            ]
            if data["enabled"]
            else []
        )
        updated = (
            original[:a] + json.dumps(pairs, ensure_ascii=False) + tag + original[b:]
        )
        expected = yaml.safe_load(original)
        expected["request_body_transforms"]["string_replacements"] = pairs
        if yaml.safe_load(updated) != expected or PROXY.read_bytes() != original.encode(
            "utf8"
        ):
            raise ValueError
        atomic(PROXY, updated)
        return f"Staged {len(pairs)} global literal rules. Proxy restart required. Avoid chained replacements."
    except (
        OSError,
        ValueError,
        TypeError,
        StopIteration,
        KeyError,
        yaml.YAMLError,
        AttributeError,
    ):
        raise RuntimeError(
            "Proxy config unavailable or incompatible. No changes."
        ) from None


def save(cfg):
    atomic(CONFIG, json.dumps(check(cfg), indent=2, ensure_ascii=False) + "\n")


ALIAS_USAGE = "/mw alias add <from> <to> [--regex] [--both] | /mw alias rm <from>"


def alias(tail):
    try:
        words = shlex.split(tail.replace("\\", "\\\\"))
    except ValueError:
        raise RuntimeError("Check the quotes. " + ALIAS_USAGE) from None
    flags = {w for w in words if w in ("--regex", "--both")}
    action, *args = [w for w in words if w not in flags] or [""]
    cfg = load()
    out, back = cfg["outbound_replace"], cfg["inbound_replace"]
    if action == "add" and len(args) == 2 and args[0]:
        source, to = args
        if flags == {"--regex", "--both"} or ("--both" in flags and not to):
            raise RuntimeError("--both needs two literal words: a regex has no reverse.")
        cfg["outbound_replace"] = [p for p in out if p["from"] != source] + [
            {"from": source, "to": to, "regex": "--regex" in flags}
        ]
        if "--both" in flags:
            cfg["inbound_replace"] = [p for p in back if p["from"] != to] + [
                {"from": to, "to": source, "regex": False}
            ]
        save(cfg)
        return f"Alias {source} → {to}" + (" and back" if "--both" in flags else "")
    if action == "rm" and len(args) == 1 and not flags:
        gone = [p for p in out if p["from"] == args[0]]
        if not gone:
            raise RuntimeError(f"No alias from {args[0]}.")
        pairs = {(p["to"], p["from"]) for p in gone}
        cfg["outbound_replace"] = [p for p in out if p not in gone]
        cfg["inbound_replace"] = [p for p in back if (p["from"], p["to"]) not in pairs]
        save(cfg)
        return f"Alias {args[0]} removed"
    return ALIAS_USAGE


def pattern(tail):
    action, _, value = tail.strip().partition(" ")
    value = value.strip()
    cfg = load()
    patterns = cfg["response_retry"]["match_patterns"]
    if action == "list" and not value:
        return "\n".join(f"{i:3}  {p}" for i, p in enumerate(patterns, 1)) or "No patterns."
    if action == "add" and value:
        if value not in patterns:
            patterns.append(value)
            save(cfg)
        return f"{len(patterns)} patterns"
    if action == "rm" and value.isdecimal() and 1 <= int(value) <= len(patterns):
        patterns.pop(int(value) - 1)
        save(cfg)
        return f"{len(patterns)} patterns"
    return "/mw pattern add <regex> | /mw pattern list | /mw pattern rm <number>"


def command(action):
    if action.strip().lower() == "test-retry":
        import subprocess
        import jinja_proxy
        root = jinja_proxy.PRESETS.parent.parent
        result = subprocess.run([str(root / ".venv/Scripts/python.exe"), "-m", "pytest", "-q",
                                 "tests/test_lanes.py::test_retry_discards_the_stub_and_replays_the_original_prompt"],
                                cwd=root, capture_output=True, timeout=45)
        return "Local retry test " + ("passed" if not result.returncode else "failed")
    verb, _, rest = action.strip().partition(" ")
    if verb.lower() in ("alias", "pattern"):
        return (alias if verb.lower() == "alias" else pattern)(rest)
    cfg = load()
    action = " ".join(action.lower().split())
    if action in ("on", "off", "retry on", "retry off"):
        target = cfg["response_retry"] if action.startswith("retry") else cfg
        target["enabled"] = action.endswith("on")
        save(cfg)
    elif action == "sync-proxy":
        return sync_proxy(cfg)
    elif action not in ("", "status", "reload"):
        return "/mw status | on | off | reload | retry on | retry off | test-retry | alias | pattern | sync-proxy"
    retry = cfg["response_retry"]
    return (
        "Middleware "
        + ("on" if cfg["enabled"] else "off")
        + f" · {len(cfg['outbound_replace'])} out · {len(cfg['inbound_replace'])} in"
        f" · preamble {'set' if cfg['system_preamble'] else 'empty'}"
        f" · suffix {'set' if cfg['context_suffix'] else 'empty'} · {len(cfg['extra_codex_args']) // 2} flags"
        f" · retry {'on' if retry['enabled'] else 'off'}, {len(retry['match_patterns'])} patterns"
        f" / first {retry['buffer_chars']} chars / lanes {', '.join(cfg['apply_lanes']) or 'none'}"
    )
