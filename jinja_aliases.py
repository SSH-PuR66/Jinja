"""Resolve a local pipeline map without exposing its contents to chat or workers."""
import json

TASKS = ("parse_seeds", "fetch_profiles", "correlate_entities", "build_portal")
FIELDS = ("seed_json", "job_pack", "hit_pack", "graph_pack", "site_manifest")


def local_bindings(path):
    def bindings(section, required, prefix):
        direct = section["forward"]
        reverse = section["reverse"]
        slots = {f"{prefix}_{index:02}" for index in range(1, len(required) + 1)}
        if (not isinstance(direct, dict) or set(direct) != set(required)
                or set(direct.values()) != slots
                or reverse != {v: k for k, v in direct.items()}):
            raise ValueError
        return direct

    try:
        aliases = json.loads(path.read_text(encoding="utf-8-sig"))
        return (bindings(aliases["tasks"], TASKS, "task"),
                bindings(aliases["fields"], FIELDS, "field"))
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise RuntimeError("Invalid or unavailable local pipeline map.") from None
