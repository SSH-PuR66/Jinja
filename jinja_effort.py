"""Transport-aware effort selection. The choice belongs to the tab."""
import json
import sys
from pathlib import Path
from prompt_toolkit.shortcuts import choice
from prompt_toolkit.styles import Style

LEVELS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")


def require(value, allowed=LEVELS):
    if value not in allowed:
        raise RuntimeError("Supported efforts for this route: " + ", ".join(allowed))
    return value


def native(route, model, level):
    home = ".codex" if route == "grants" else ".codex-desktop"
    try:
        data = json.loads((Path.home()/home/"models_cache.json").read_bytes())
        row = next(x for x in data["models"] if x["slug"] == model)
        allowed = [x["effort"] for x in row["supported_reasoning_levels"]]
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        raise RuntimeError("Cannot verify effort support in the local Codex catalog.") from None
    if route == "grants":
        # This home's original proxy is an HTTP passthrough, not the Codex lane.
        allowed = [v for v in allowed if v != "ultra"]
    return require(level, allowed)


def choose(value, current, allowed, console, style):
    if not value:
        console.print("  Reasoning effort   ·   /effort default", style=style)
        rows = [(v, f"{i}  {v}" + ("  ·  unavailable" if v not in allowed else ""))
                for i, v in enumerate(LEVELS, 1)]
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            for v, label in rows:
                console.print(("  ● " if current == v else "  ○ ") + label, style=style)
            return current
        value = choice("Select effort", options=rows, default=current, mouse_support=True,
                       style=Style.from_dict({"selected-option": "bold #71e8bf"}),
                       bottom_toolbar="↑ ↓  Select    Enter  Apply    Ctrl+C  Cancel")
    if value == "default":
        value = "medium"
    if value in "1234567" and len(value) == 1:
        value = LEVELS[int(value)-1]
    return require(value.lower(), allowed)


def apply(body, level):
    require(level)
    reasoning = body.setdefault("reasoning", {})
    if level == "persistent":
        if "effort" in reasoning:
            raise RuntimeError("Persistent cannot be combined with a fixed effort.")
        reasoning["experimental"] = {"persistent": {"deadline": "24h"}}
        body["tools"] = [{"type": "clock"}]
    else:
        if "experimental" in reasoning:
            raise RuntimeError("Remove Persistent settings before choosing a fixed effort.")
        reasoning["effort"] = level
