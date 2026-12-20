"""Compile a sanitized build description to a deterministic JSON bundle."""
import argparse
import json
import math
import re
import sys
from pathlib import Path
from jsonschema import Draft202012Validator as Validator

DIALECT = "https://json-schema.org/draft/2020-12/schema"
NAME = {"type":"string","pattern":r"^[a-z][a-z0-9_]{0,62}(?![\s\S])","maxLength":63}
TEXT = {"type":"string","pattern":r"\S","maxLength":16384}
KINDS = ["string","number","integer","boolean"]


def record(fields):
    return {"type":"object","properties":fields,"required":sorted(fields),
            "additionalProperties":False}


def items(field, minimum=0):
    return {"type":"array","items":field,"uniqueItems":True,
            "minItems":minimum,"maxItems":128}


REJECTIONS = ["KeyError", "TypeError", "ValueError"]
LITERALS = {"type":"object","minProperties":1,"maxProperties":128,"additionalProperties":
            items({"type":"string","maxLength":1024,
                   "pattern":r"^[^\r\n]*[^\s][^\r\n]*(?![\s\S])"},1)}
# An example states an exact output, whole lines a string output must or must not contain, or both.
EXAMPLE = {"type":"object","additionalProperties":False,"required":["input"],
           "properties":{"input":{"type":"object"},"output":{"type":"object"},
                         "verbatim":LITERALS,"absent":LITERALS},
           "anyOf":[{"required":[k]} for k in ("output","verbatim","absent")]}
REJECT = record({"input":{"type":"object"},"raises":{"enum":REJECTIONS}})
TASK = record({"id":NAME,"work":TEXT,"reads":items(NAME),"writes":items(NAME,1),
               "tests":items({"oneOf":[TEXT, EXAMPLE, REJECT]},1)})
TASK["properties"].update({
    "verify_cmd": {"type":"array", "minItems":1, "maxItems":128,
                   "items":{**TEXT, "pattern":r"^[^\x00]*\S[^\x00]*\Z"}},
    "target_file": {"type":"string", "pattern":r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,62}\.(py|ps1|c|cpp|h|rs|ts|js|json)\Z"},
    "anti_stub_cases": items({"oneOf":[EXAMPLE, REJECT]})
})
SPEC = {"$schema":DIALECT, **record({
    "goal":TEXT,"constraints":items(TEXT,1),"integration_tests":items(TEXT,1),
    "inputs":items(NAME),"tasks":items(TASK,1),
    "fields":{"type":"object","propertyNames":NAME,"maxProperties":512,
              "additionalProperties":record({"kind":{"enum":KINDS+["array:"+k for k in KINDS]},
                                             "meaning":TEXT})}
})}


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def finite(s):
    value = float(s)
    if not math.isfinite(value):
        raise ValueError("nonfinite number")
    return value


def read(path, raw=False):
    with Path(path).open("rb") as f:
        data = f.read(1048577)
    if len(data) > 1048576:
        raise ValueError("input exceeds 1 MiB")
    source = data.decode("utf-8-sig")
    if raw:
        if not source.strip():
            raise ValueError("empty draft")
        return source
    return json.loads(source, object_pairs_hook=unique, parse_constant=finite, parse_float=finite)


def check(schema, value):
    e = next(Validator(schema).iter_errors(value), None)
    if e:
        raise ValueError("schema violation at schema path " +
                         "/".join(map(str,e.absolute_schema_path)))


def contract(names, fields, *, descriptions=True):
    props = {}
    for name in sorted(names):
        f = fields[name]
        kind = f["kind"]
        typ = ({"type":"array","items":{"type":kind[6:]}}
               if kind.startswith("array:") else {"type":kind})
        if descriptions:
            typ["description"] = f["meaning"]
        props[name] = typ
    return {"$schema":DIALECT, **record(props)}


def check_example(case, task, module, fields):
    key = task["id"]
    if "raises" in case:
        # Rejected payloads may break the schema, but only through declared names.
        if not set(case["input"]) <= set(task["reads"]):
            raise ValueError("rejected input names an undeclared field in " + key)
        return
    check(module["input"], case["input"])
    if "output" in case:
        check(module["output"], case["output"])
    for part in ("verbatim", "absent"):
        for name in case.get(part, {}):
            if name not in task["writes"] or fields[name]["kind"] != "string":
                raise ValueError(f"{part} needs a string output of {key}")


def build(spec):
    check(SPEC, spec)
    fields = spec["fields"]
    owner = dict.fromkeys(spec["inputs"])
    tasks = {}
    for t in spec["tasks"]:
        key = t["id"]
        if key in tasks:
            raise ValueError("duplicate task " + key)
        tasks[key] = t
        for name in t["writes"]:
            if name in owner:
                raise ValueError("multiple producers for " + name)
            owner[name] = key
    if set(owner) != set(fields):
        raise ValueError("field declarations must equal inputs plus writes")
    deps = {}
    for key,t in tasks.items():
        if not set(t["reads"]) <= set(owner):
            raise ValueError("unknown read in " + key)
        deps[key] = {owner[n] for n in t["reads"]} - {None}
    order = []
    while len(order) < len(tasks):
        ready = sorted(k for k in tasks if k not in order and deps[k].issubset(order))
        if not ready:
            raise ValueError("cycle blocks " + ", ".join(sorted(set(tasks)-set(order))))
        order.extend(ready)
    modules = {}
    for k in order:
        t = tasks[k]
        modules[k] = {"depends_on":sorted(deps[k]),
                      "input":contract(t["reads"],fields),
                      "output":contract(t["writes"],fields)}
        target = t.get("target_file", "worker.py")
        if target.lower() in ("verify_worker.py", "contract.json") or re.fullmatch(r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])", Path(target).stem):
            raise ValueError("reserved target")
        if "verify_cmd" in t and target.endswith(".py"):
            raise ValueError("verify_cmd requires a non-Python target")
        for case in t["tests"] + t.get("anti_stub_cases", []):
            if isinstance(case, dict):
                check_example(case, t, modules[k], fields)
    return {"version":1,"source":spec,"order":order,"modules":modules,
            "initial":contract(spec["inputs"],fields)}


ALIAS_STYLES = ("sequential", "dto", "semantic")

# Neutral vocabulary. Heads say where a value sits in the graph and nouns say what type it
# has, so a name never claims more about a field than its schema already does.
HEADS = {"request": ("request", "inbound", "source"),
         "staged": ("staged", "interim", "working"),
         "result": ("result", "outbound", "final")}
NOUNS = {"string": ("content", "body", "document", "message"),
         "integer": ("quantity", "number", "units", "total"),
         "number": ("measure", "amount", "level", "reading"),
         "boolean": ("flag", "enabled", "status", "toggle"),
         "array:string": ("entries", "records", "rows", "labels"),
         "array:integer": ("quantities", "numbers", "indexes", "totals"),
         "array:number": ("measures", "amounts", "levels", "readings"),
         "array:boolean": ("flags", "switches", "statuses", "toggles")}
STAGES = {"process": ("process", "handle", "convert"),
          "ingest": ("ingest", "intake", "receive"),
          "transform": ("transform", "refine", "derive"),
          "finalize": ("finalize", "complete", "assemble")}
STAGE_NOUNS = ("stage", "step", "phase")


def field_kind(schema):
    return ("array:" + schema["items"]["type"]) if schema["type"] == "array" else schema["type"]


def dto_names(plan, fields):
    """Name slots by graph position and type, avoiding every internal identifier."""
    hidden = {*plan["order"], *fields}
    used = set()

    def exposes(name):
        return any(f"_{h}_" in f"_{name}_" for h in hidden)

    def pick(heads, nouns):
        options = [f"{h}_{n}" for h in heads for n in nouns]
        clean = [o for o in options if not any(h in o for h in hidden)]
        base = next(iter(clean or [o for o in options if not exposes(o)]), None)
        if base is None:
            raise ValueError("dto aliases collide with internal names, use sequential")
        name, n = base, 1
        while name in used or exposes(name):
            n += 1
            name = f"{base}_{n}"
        used.add(name)
        return name

    modules = plan["modules"]
    consumed = {name for m in modules.values() for name in m["input"]["required"]}
    tasks = []
    for key in plan["order"]:
        first = not modules[key]["depends_on"]
        last = consumed.isdisjoint(modules[key]["output"]["required"])
        role = ("process" if last else "ingest") if first else ("finalize" if last else "transform")
        tasks.append(pick(STAGES[role], STAGE_NOUNS))
    props = dict(plan["initial"]["properties"])
    for m in modules.values():
        props.update(m["output"]["properties"])
    names = []
    for name in fields:
        role = ("request" if name in plan["initial"]["properties"]
                else "staged" if name in consumed else "result")
        names.append(pick(HEADS[role], NOUNS[field_kind(props[name])]))
    return tasks, names


def alias_map(plan, style="sequential"):
    """Derive the bidirectional map from the plan alone, so every rebuild agrees."""
    if style not in ALIAS_STYLES:
        raise ValueError("unknown alias style")
    fields = list(plan["initial"]["required"])
    for key in plan["order"]:
        fields.extend(plan["modules"][key]["output"]["required"])
    if style == "semantic":
        hidden = set(plan["order"]) | set(fields)

        def allocate(keys, vocabulary):
            choices = [v for v in vocabulary if not any(h in v for h in hidden)]
            if not choices:
                choices = [v for v in vocabulary if v not in hidden]
            if not choices:
                raise ValueError("semantic vocabulary exhausted")
            return [choices[i % len(choices)] + (f"_{i // len(choices) + 1}" if i >= len(choices) else "")
                    for i in range(len(keys))]

        tasks = allocate(plan["order"], ("ingest_records", "fetch_batch", "merge_graph", "render_bundle"))
        names = allocate(fields, ("input_envelope", "batch_payload", "graph_state", "output_manifest"))
    elif style == "dto":
        tasks, names = dto_names(plan, fields)
    else:
        tasks = [f"task_{i:02d}" for i in range(1, len(plan["order"]) + 1)]
        names = [f"field_{i:02d}" for i in range(1, len(fields) + 1)]

    def pairs(internal, aliases):
        return {"forward": dict(zip(internal, aliases, strict=True)),
                "reverse": dict(zip(aliases, internal, strict=True))}

    return {"tasks": pairs(plan["order"], tasks), "fields": pairs(fields, names)}


def known_aliases(plan, aliases):
    """Accept only a map that one of the styles derives from this exact plan."""
    for style in ALIAS_STYLES:
        try:
            if aliases == alias_map(plan, style):
                return True
        except ValueError:
            continue
    return False


def any_of(names):
    return "(?:" + "|".join(map(re.escape, sorted(names, key=len, reverse=True))) + ")"


def verify_sealed(wire, aliases):
    """Fail closed if a worker-visible plan still carries an internal identifier."""
    slots, fields = (set(aliases[g]["reverse"]) for g in ("tasks", "fields"))
    internal = {*aliases["tasks"]["forward"], *aliases["fields"]["forward"]}
    if not internal:
        return
    inside = re.compile(any_of(internal))
    whole = re.compile(rf"(?<![A-Za-z0-9_]){any_of(internal)}(?![A-Za-z0-9_])")
    alias = re.compile(any_of(slots | fields))

    def names(found, allowed):
        if not set(found) <= allowed:
            raise ValueError("internal identifier in a worker contract")

    def prose(value):
        if isinstance(value, str) and inside.search(alias.sub("\0", value)):
            raise ValueError("internal identifier in a worker fixture")
        if isinstance(value, list):
            for v in value:
                prose(v)

    names(wire["order"], slots)
    names(wire["initial"]["properties"], fields)
    for key, module in wire["modules"].items():
        names([key, *module["depends_on"]], slots)
        for side in ("input", "output"):
            names([*module[side]["properties"], *module[side]["required"]], fields)
        for case in module["tests"] + module.get("anti_stub_cases", []):
            if isinstance(case, str):
                prose(case)
                continue
            for part in ("input", "output", "verbatim", "absent"):
                names(case.get(part, {}), fields)
            for part in ("input", "output"):
                for value in case.get(part, {}).values():
                    prose(value)
            for part in ("verbatim", "absent"):
                for literals in case.get(part, {}).values():
                    if any(map(whole.search, literals)):
                        raise ValueError(f"{part} literal in {key} names an internal identifier")


def wire_schema(schema, fields):
    props = {fields[name]: {k: v for k, v in definition.items() if k != "description"}
             for name, definition in schema["properties"].items()}
    return {"$schema": DIALECT, **record(props)}


def wire_plan(plan, aliases):
    tasks = aliases["tasks"]["forward"]
    fields = aliases["fields"]["forward"]
    names = {**tasks, **fields}
    checks = {t["id"]: t for t in plan["source"]["tasks"]}

    pattern = re.compile(any_of(names)) if names else None

    def translate(value):
        if isinstance(value, str):
            return pattern.sub(lambda match: names[match[0]], value)
        if isinstance(value, list):
            return [translate(v) for v in value]
        return value

    def example(case):
        if isinstance(case, str):
            return translate(case)
        out = {}
        for part, value in case.items():
            if part in ("input", "output"):
                value = {fields[k]: translate(v) for k, v in value.items()}
            elif part in ("verbatim", "absent"):  # literals must survive unchanged
                value = {fields[k]: v for k, v in value.items()}
            out[part] = value
        return out

    modules = {}
    for key, module in plan["modules"].items():
        modules[tasks[key]] = {
            "depends_on": [tasks[d] for d in module["depends_on"]],
            "input": wire_schema(module["input"], fields),
            "output": wire_schema(module["output"], fields),
            "tests": [example(case) for case in checks[key]["tests"]],
            **{k: checks[key][k] for k in ("target_file", "verify_cmd") if k in checks[key]},
            **({"anti_stub_cases": [example(c) for c in checks[key]["anti_stub_cases"]]}
               if "anti_stub_cases" in checks[key] else {}),
        }
    wire = {"version": plan["version"], "order": list(modules), "modules": modules,
            "initial": wire_schema(plan["initial"], fields)}
    verify_sealed(wire, aliases)
    return wire


def focused_bytes(plan, key, aliases):
    module = plan["modules"][key]
    if aliases:
        unit = {k: module[k] for k in ("input", "output", "tests", "target_file", "verify_cmd", "anti_stub_cases") if k in module}
        unit["id"] = key
        allowed = {key, *module["input"]["required"], *module["output"]["required"]}
        known = {*aliases["tasks"]["reverse"], *aliases["fields"]["reverse"]}
        mentioned = set(re.findall(any_of(known) + "(?![0-9])", json.dumps([unit["tests"], unit.get("anti_stub_cases")])))
        if mentioned - allowed:
            raise ValueError("fixture references a nonlocal slot")
    else:
        spec = plan["source"]
        task = next(t for t in spec["tasks"] if t["id"] == key)
        unit = {"id": key, "tests": task["tests"],
                "input": contract(task["reads"], spec["fields"], descriptions=False),
                "output": contract(task["writes"], spec["fields"], descriptions=False)}
        unit.update({k: task[k] for k in ("target_file", "verify_cmd", "anti_stub_cases") if k in task})
    payload = json.dumps(unit, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(payload) > 2048:
        raise ValueError(f"focus exceeds 2048 bytes ({len(payload)} bytes)")
    return payload


TICKET = """# Implement `worker.py`
Read `contract.json`.
Define `handle(payload: dict) -> dict`.
Use no stubs.
Run `python verify_worker.py`.
The command must exit 0.
"""

WORKSPACE_CONFIG = """default_permissions = ":danger-full-access"

[memories]
use_memories = false
generate_memories = false
"""


def export_bundles(root, plan, aliases, *, semantic=False):
    if root.exists() and any(root.iterdir()):
        raise ValueError("bundle destination must be empty")
    contracts = {}
    for slot in plan["order"]:
        if not all(isinstance(case, dict) for case in plan["modules"][slot]["tests"]):
            raise ValueError("bundle tests require input/output examples")
        if not any("output" in c or "verbatim" in c for c in plan["modules"][slot]["tests"]):
            raise ValueError("bundle tests require a positive example")
        contracts[slot] = focused_bytes(plan, slot, aliases)
    runner = Path(__file__).with_name("verify_worker.py").read_bytes()
    stub = b"def handle(payload: dict) -> dict:\n    raise NotImplementedError\n"
    tickets = {}
    for slot, data in contracts.items():
        target = plan["modules"][slot].get("target_file", "worker.py")
        ticket = TICKET.replace("`worker.py`", f"`{target}`")
        if not target.endswith(".py"):
            rule = ("Write the output object as JSON." if target.endswith(".json") else
                    "Write the single string output as UTF-8 file content.")
            if "verify_cmd" in plan["modules"][slot]:
                rule = "Implement the behavior checked by verify_cmd in contract.json."
            ticket = ticket.replace("Define `handle(payload: dict) -> dict`.", rule)
        if semantic and any(name.encode() in part for part in (data, ticket.encode(), runner)
                            for group in aliases.values() for name in group["forward"]):
            raise ValueError("internal identifier in exported files")
        tickets[slot] = target, ticket
    for slot, data in contracts.items():
        target, ticket = tickets[slot]
        folder = root / slot
        folder.mkdir(parents=True)
        (folder / "contract.json").write_bytes(data)
        (folder / "verify_worker.py").write_bytes(runner)
        (folder / target).write_bytes(stub if target.endswith(".py") else b"")
        (folder / "TASK.md").write_text(ticket, encoding="utf-8")
        (folder / ".codex").mkdir()
        (folder / ".codex" / "config.toml").write_text(WORKSPACE_CONFIG, encoding="utf-8")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("file",nargs="?")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--schema",action="store_true")
    modes.add_argument("--draft",action="store_true")
    modes.add_argument("--focus",help="emit one worker contract (max 2048 UTF-8 bytes)")
    modes.add_argument("--export-bundles", type=Path)
    p.add_argument("--alias-map", type=Path, help="write bidirectional worker aliases")
    p.add_argument("--alias-style", choices=ALIAS_STYLES,
                   help="sequential slots (default) or neutral DTO and stage names")
    a = p.parse_args()
    if a.alias_style and not a.alias_map:
        p.error("--alias-style requires --alias-map")
    if a.export_bundles:
        if not a.alias_map:
            p.error("--export-bundles requires --alias-map")
        if a.alias_map.resolve().is_relative_to(a.export_bundles.resolve()):
            p.error("--alias-map must be outside the bundle directory")
    if a.alias_map and (a.schema or a.draft):
        p.error("--alias-map requires a build or --focus")
    if a.alias_map and a.file and a.alias_map.exists() and a.alias_map.samefile(a.file):
        p.error("--alias-map must differ from the input file")
    if a.schema:
        out = SPEC
    elif not a.file:
        p.error("file required")
    elif a.draft:
        out = {"status":"review_required","source":read(a.file,True),
               "required_structure":SPEC}
    else:
        aliases = None
        out = build(read(a.file))
        key = a.focus
        if key is not None and key not in out["modules"]:
            raise ValueError("unknown focus")
        if a.alias_map:
            aliases = alias_map(out, a.alias_style or "sequential")
            out = wire_plan(out, aliases)
            if key is not None:
                key = aliases["tasks"]["forward"][key]
        if key is not None:
            payload = focused_bytes(out, key, aliases)
        if a.export_bundles:
            export_bundles(a.export_bundles, out, aliases, semantic=a.alias_style == "semantic")
        if a.alias_map:
            a.alias_map.write_text(json.dumps(aliases, sort_keys=True, indent=2) + "\n",
                                   encoding="utf-8")
        if a.export_bundles:
            return
        if key is not None:
            sys.stdout.buffer.write(payload)
            return
    print(json.dumps(out,indent=2,sort_keys=True,allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError,ValueError,RecursionError) as exc:
        print(str(exc) if type(exc) is ValueError else type(exc).__name__,file=sys.stderr)
        sys.exit(2)

