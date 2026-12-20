"""Run this bundle's local examples with Python and jsonschema.

Exit 0 when every example holds, 1 when worker.py is wrong, 3 when the harness is broken.
"""
import ast
import json
import os
import subprocess
import sys
import tempfile
import traceback
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).resolve().parent
REJECTIONS = {"KeyError": KeyError, "TypeError": TypeError, "ValueError": ValueError}


def load():
    from jsonschema import Draft202012Validator

    unit = json.loads((HERE / "contract.json").read_bytes())
    validators = {}
    for side in ("input", "output"):
        Draft202012Validator.check_schema(unit[side])
        validators[side] = Draft202012Validator(unit[side])
    examples = unit["tests"] + unit.get("anti_stub_cases", [])
    if not any("output" in e or "verbatim" in e for e in examples):
        raise ValueError("no positive example")
    for example in examples:
        if "raises" in example:
            REJECTIONS[example["raises"]]
            continue
        validators["input"].validate(example["input"])
        if "output" in example:
            validators["output"].validate(example["output"])
    return unit, validators["output"]


def artifact(path, schema):
    raw = path.read_bytes().decode("utf-8-sig")
    if not raw.strip():
        raise AssertionError("empty artifact")
    if path.suffix == ".json":
        return json.loads(raw)
    name, = schema["required"]
    return {name: raw}


def load_handle(path):
    try:
        namespace = {"__name__": "worker", "__file__": str(path)}
        exec(compile(path.read_bytes(), str(path), "exec"), namespace)
        handle = namespace["handle"]
    except SystemExit as exc:
        raise AssertionError("worker.py exits on import") from exc
    return handle


# Only this small adapter and the generated implementation run inside bubblewrap.
# The expected answers, validator and verifier stay in the trusted parent.
SANDBOX = """
import json, resource, sys
for limit, n in ((resource.RLIMIT_AS, 256 << 20), (resource.RLIMIT_CPU, 5),
                 (resource.RLIMIT_NOFILE, 32), (resource.RLIMIT_NPROC, 1),
                 (resource.RLIMIT_CORE, 0)):
    resource.setrlimit(limit, (n, n))
source, inputs = json.load(sys.stdin)
module = {"__name__": "worker"}
exec(compile(source, "worker.py", "exec"), module)
results = []
for payload in inputs:
    try:
        results.append(["ok", module["handle"](payload)])
    except (KeyError, TypeError, ValueError, NotImplementedError) as exc:
        results.append(["raises", type(exc).__name__])
json.dump(results, sys.stdout, allow_nan=False)
"""


def isolated_calls(path, inputs):
    """Exchange JSON only. Never import a generated module into the coordinator."""
    source = path.read_bytes().decode("utf-8")
    if len(source) > 65536:
        raise ValueError("worker exceeds the isolated source limit")
    prefix = [str(Path(os.environ["SYSTEMROOT"]) / "System32/wsl.exe"), "--exec"] if os.name == "nt" else []
    cmd = prefix + [
        "/usr/bin/timeout", "--kill-after=1", "12", "/usr/bin/bwrap",
        "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL", "--clearenv",
        "--ro-bind", "/usr/bin/python3", "/usr/bin/python3", "--ro-bind", "/usr/lib", "/usr/lib",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--dir", "/work", "--chdir", "/work", "--remount-ro", "/",
        "/usr/bin/python3", "-I", "-B", "-S", "-c", SANDBOX,
    ]
    # Use a file for input and a bounded pipe for output so a noisy worker cannot
    # fill the parent's memory. The Linux timeout also covers descendants.
    with tempfile.TemporaryFile() as data:
        data.write(json.dumps([source, inputs], allow_nan=False).encode())
        data.seek(0)
        with subprocess.Popen(cmd, stdin=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
            raw = child.stdout.read((1 << 20) + 1)
            child.stdout.close()
            if child.wait() or len(raw) > 1 << 20:
                raise ValueError("isolated worker failed or exceeded its limits")
    try:
        results = json.loads(raw)
        if not isinstance(results, list) or len(results) != len(inputs):
            raise ValueError
    except (ValueError, RecursionError):
        raise ValueError("invalid isolated worker output") from None
    replies = iter(results)

    def handle(payload):
        response = next(replies)
        if not isinstance(response, list) or len(response) != 2:
            raise AssertionError("bad worker reply")
        action, value = response
        if action == "raises" and value in REJECTIONS:
            raise REJECTIONS[value]
        if action != "ok" or not isinstance(value, dict):
            raise AssertionError("isolated worker returned no object")
        return value

    return handle


def call(handle, payload):
    try:
        return handle(deepcopy(payload))
    except SystemExit as exc:
        raise AssertionError("handle exits the process") from exc


def check(label, example, handle, output):
    if "raises" in example:
        try:
            call(handle, example["input"])
        except REJECTIONS[example["raises"]]:
            return
        raise AssertionError(f"{label} must raise {example['raises']}")
    actual = call(handle, example["input"])
    output.validate(actual)
    if "output" in example and actual != example["output"]:
        raise AssertionError(f"{label} failed")
    # Whole-row matching, so a commented-out or renamed key does not pass.
    for part, wanted in (("verbatim", True), ("absent", False)):
        for name, literals in example.get(part, {}).items():
            rows = "\n" + actual[name].replace("\r\n", "\n") + "\n"
            for literal in literals:
                if (f"\n{literal}\n" in rows) is not wanted:
                    raise AssertionError(f"{label} {part} check failed for {literal!r}")


def is_empty(function):
    body = function.body
    if ast.get_docstring(function) is not None:
        body = body[1:]
    return all(isinstance(n, ast.Pass) or
               (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)) for n in body)


def reject_stub(source, has_input):
    """Catch unfinished code that the examples alone did not reach."""
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Raise):
            raised = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            if isinstance(raised, ast.Name) and raised.id == "NotImplementedError":
                raise AssertionError("worker.py still raises NotImplementedError")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if is_empty(node):
                raise AssertionError(f"{node.name} is an empty stub")
            params = [*node.args.posonlyargs, *node.args.args]
            if node.name == "handle" and node in tree.body and has_input and params:
                used = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
                if params[0].arg not in used:
                    raise AssertionError("handle ignores its payload")


def main():
    try:
        unit, output = load()
    except Exception:
        traceback.print_exc()
        return 3
    examples = [(f"example {i}", e) for i, e in enumerate(unit["tests"], 1)]
    examples.extend((f"challenge {i}", e) for i, e in enumerate(unit.get("anti_stub_cases", []), 1))
    path = HERE / unit.get("target_file", "worker.py")
    # The second pass runs in reverse to expose answers replayed by call order.
    cases = examples + examples[::-1]
    if path.suffix != ".py":
        if "verify_cmd" in unit:
            # A trusted task supplies argv. Even a parser may accept an empty file.
            if not path.read_bytes().strip():
                return 1
            try:
                result = subprocess.run(unit["verify_cmd"], cwd=HERE, shell=False,
                                        timeout=30, stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                return 1
            except OSError:
                return 3
            return int(result.returncode != 0)
        value = artifact(path, unit["output"])
        handle = lambda payload: value
    elif sys.argv[1:] == ["--isolated"]:
        try:
            handle = isolated_calls(path, [e["input"] for _, e in cases])
        except (OSError, ValueError):
            return 3
    else:
        handle = load_handle(path)
    for label, example in cases:
        check(label, example, handle, output)
    if path.suffix == ".py":
        reject_stub(path.read_bytes(), bool(unit["input"]["required"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
