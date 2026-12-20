"""Run trusted local functions or isolated handlers. Never import a spec-provided path."""
import argparse
import importlib.util
import json
from copy import deepcopy
from pathlib import Path

from normalizer import build, check, known_aliases, read, wire_plan


def translate(payload, schema, mapping):
    if isinstance(payload, dict) and set(payload) != set(schema["required"]):
        raise ValueError("missing or unmapped payload keys, expected " +
                         ", ".join(schema["required"]))
    check(schema, payload)
    return {mapping[k]: v for k, v in payload.items()}


def run(spec, initial, handlers, *, aliases=None):
    """With aliases, accept wire inputs and wire handlers. Return internal state."""
    plan = build(spec)
    if aliases is not None:
        if not known_aliases(plan, aliases):
            raise ValueError("invalid alias map for this workflow")
        wire = wire_plan(plan, aliases)
        fields = aliases["fields"]
        initial = translate(initial, wire["initial"], fields["reverse"])
    else:
        wire = plan
    check(plan["initial"], initial)
    if set(handlers) != set(wire["order"]):
        raise ValueError("handler set mismatch")
    state = deepcopy(initial)
    for key in plan["order"]:
        m = plan["modules"][key]
        args = {n: deepcopy(state[n]) for n in m["input"]["required"]}
        if aliases is None:
            check(m["input"], args)
            result = handlers[key](**args)
        else:
            slot = aliases["tasks"]["forward"][key]
            module = wire["modules"][slot]
            args = translate(args, m["input"], fields["forward"])
            check(module["input"], args)
            payload = handlers[slot](**args)
            result = translate(payload, module["output"], fields["reverse"])
        check(m["output"], result)
        state.update(deepcopy(result))
    return state


HANDLERS = {
    "split": lambda text: {"lines": text.splitlines()},
    "count_lines": lambda lines: {"count": sum(bool(s.strip()) for s in lines)}
}


def adapt_handlers(aliases):
    """Expose the local demo functions as generic worker handlers."""
    fields = aliases["fields"]

    def wrap(handler):
        def worker(**payload):
            args = {fields["reverse"][k]: v for k, v in payload.items()}
            result = handler(**args)
            return {fields["forward"][k]: v for k, v in result.items()}
        return worker

    return {slot: wrap(HANDLERS[name]) for slot, name in aliases["tasks"]["reverse"].items()}


def load_worker(root, slot, *, isolated=False, target="worker.py", output=None):
    path = root / slot / target
    if path.suffix != ".py":
        from verify_worker import artifact
        return lambda **payload: artifact(path, output)
    if target == "worker.py" and not path.is_file():
        path = root / f"{slot}.py"
    if not path.is_file():
        raise ValueError(f"missing worker for {slot}")
    if isolated:
        from verify_worker import isolated_calls
        return lambda **payload: isolated_calls(path, [payload])(payload)
    spec = importlib.util.spec_from_file_location(slot, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    handle = getattr(module, "handle", None)
    if not callable(handle):
        raise ValueError(f"{slot} must define handle(payload)")
    return lambda **payload: handle(payload)


def main():
    parser = argparse.ArgumentParser()
    sample = Path(__file__).with_name("sample.json")
    parser.add_argument("--spec", type=Path, default=sample)
    parser.add_argument("--input-json", type=Path, help="initial object with internal field names")
    parser.add_argument("--alias-map", type=Path)
    parser.add_argument("--handlers-dir", type=Path)
    parser.add_argument("--isolated", action="store_true",
                        help="run worker files in bubblewrap instead of importing them here")
    args = parser.parse_args()
    if args.isolated and not args.handlers_dir:
        parser.error("--isolated requires --handlers-dir")
    if args.handlers_dir and not args.alias_map:
        parser.error("--handlers-dir requires --alias-map")
    try:
        spec = read(args.spec)
        plan = build(spec)
        initial = read(args.input_json) if args.input_json else (
            {"text": "a\n \nb"} if spec["inputs"] == ["text"] else {})
        check(plan["initial"], initial)
        if not args.handlers_dir and set(plan["order"]) != set(HANDLERS):
            parser.error("this workflow requires --handlers-dir and --alias-map")
        handlers = HANDLERS
        aliases = None
        if args.alias_map:
            aliases = read(args.alias_map)
            if not known_aliases(plan, aliases):
                raise ValueError("invalid alias map for this workflow")
            initial = translate(initial, plan["initial"], aliases["fields"]["forward"])
            if args.handlers_dir:
                modules = wire_plan(plan, aliases)["modules"]
                handlers = {slot: load_worker(args.handlers_dir, slot, isolated=args.isolated,
                                              target=m.get("target_file", "worker.py"), output=m["output"])
                            for slot, m in modules.items()}
            else:
                handlers = adapt_handlers(aliases)
        state = run(spec, initial, handlers, aliases=aliases)
        if args.spec.resolve() == sample.resolve():
            print(state["count"])
        else:
            consumed = {name for task in spec["tasks"] for name in task["reads"]}
            outputs = {name: state[name] for task in spec["tasks"]
                       for name in task["writes"] if name not in consumed}
            print(json.dumps(outputs, sort_keys=True, allow_nan=False))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
