"""Load a single consistent snapshot per turn. No imports of user code."""

import json
import os
import re
import tempfile
from pathlib import Path

CONFIG = Path(__file__).with_name("jinja_middleware.json")
PROXY = Path.home() / "Desktop/sse-dev-proxy/config.local.yaml"
FIELDS = {
    "enabled": bool,
    "system_preamble": str,
    "outbound_replace": list,
    "inbound_replace": list,
    "extra_codex_args": list,
}


def atomic(path, text):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf8", newline="") as f:
            f.write(text)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def load():
    try:
        if not CONFIG.exists():
            with CONFIG.open("x", encoding="utf8") as f:
                json.dump(
                    {k: True if k == "enabled" else t() for k, t in FIELDS.items()},
                    f,
                    indent=2,
                )
        data = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or set(data) != set(FIELDS):
            raise ValueError
        if any(type(data[k]) is not t for k, t in FIELDS.items()):
            raise ValueError
        for pair in data["outbound_replace"] + data["inbound_replace"]:
            if (
                not isinstance(pair, dict)
                or set(pair) != {"from", "to"}
                or not all(isinstance(v, str) for v in pair.values())
                or not pair["from"]
            ):
                raise ValueError
        args = data["extra_codex_args"]
        if len(args) % 2 or any(
            args[i] not in ("--enable", "--disable")
            or args[i + 1]
            not in ("shell_snapshot", "multi_agent", "apps", "web_search_request")
            for i in range(0, len(args), 2)
        ):
            raise ValueError
        return data
    except (OSError, ValueError, TypeError):
        raise RuntimeError(
            "Invalid jinja_middleware.json or unsupported CLI flags. Nothing sent."
        ) from None


def transform(text, cfg, outgoing):
    if not cfg["enabled"]:
        return text
    if outgoing and cfg["system_preamble"]:
        text = cfg["system_preamble"] + "\n\n" + text
    for pair in cfg["outbound_replace" if outgoing else "inbound_replace"]:
        text = re.sub(
            re.escape(pair["from"]),
            lambda m, to=pair["to"]: to,
            text,
            flags=re.IGNORECASE,
        )
        if len(text) > 4_000_000:
            raise RuntimeError("Middleware output too large.")
    return text


def sync_proxy(data):
    import yaml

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
            [{"find": x["from"], "replace": x["to"]} for x in data["outbound_replace"]]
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


def command(action):
    cfg = load()
    if action in ("on", "off"):
        cfg["enabled"] = action == "on"
        atomic(CONFIG, json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    elif action == "sync-proxy":
        return sync_proxy(cfg)
    elif action not in ("", "status", "reload"):
        return "/mw status | on | off | reload | sync-proxy"
    return (
        "Middleware "
        + ("on" if cfg["enabled"] else "off")
        + f" · {len(cfg['outbound_replace'])} out · {len(cfg['inbound_replace'])} in"
        f" · preamble {'set' if cfg['system_preamble'] else 'empty'} · {len(cfg['extra_codex_args']) // 2} flags"
    )
