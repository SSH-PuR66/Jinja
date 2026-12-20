"""Forge 1.0 preview. Offline commands require only Python."""
import hashlib
import json
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

VERSION = "1.0.0-preview"
MODEL = "gpt-6.3-astra"
OPS = {"trim": "strip", "normalize": "casefold", "uppercase": "upper", "title": "title",
       "reverse": None, "spaces": None}
LEVELS = ("low", "medium", "high", "xhigh", "max", "ultra", "persistent")


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest() if data is not None else "-"


def require(ok, message="Invalid Forge contract. See FORGE.md."):
    if not ok:
        raise RuntimeError(message)


def oracle(op, x):
    if op == "reverse":
        return "".join(reversed(x))
    if op == "spaces":
        import re
        return re.sub(r"\s+", " ", x.strip())
    return getattr(str, OPS[op])(x)


def demo(seed=19, ops=("trim", "normalize", "spaces")):
    rng = random.Random(seed)
    inputs = ["  Red   Fox ", "\tBLUE  SKY ", "  Straße\tFOO  ", " ", "A\nB"]
    inputs += ["".join(rng.choices(" AßbΩ\txy!", k=18)) for _ in range(12)]
    rows = []
    for x in inputs:
        row = [x]
        for op in ops:
            row.append(oracle(op, row[-1]))
        rows.append(row)
    return dict(engine="offline", steps=[dict(work=op) for op in ops], cases=rows[:2], hidden=rows[2:])


def compile_plan(data, effort):
    require(isinstance(data, dict) and set(data) == {"engine", "steps", "cases", "hidden"})
    engine, steps = data["engine"], data["steps"]
    require(engine in ("offline", "astra", "native") and isinstance(steps, list) and 1 <= len(steps) <= 32)
    for step in steps:
        require(isinstance(step, dict) and set(step) <= {"work", "effort"} and
                isinstance(step.get("work"), str) and step["work"].strip())
        require(step.setdefault("effort", effort) in LEVELS)
        if engine == "offline":
            require(step["work"] in OPS)
    for k in ("cases", "hidden"):
        require(isinstance(data[k], list) and 2 <= len(data[k]) <= 128)
        for row in data[k]:
            require(isinstance(row, list) and len(row) == len(steps)+1)
            if engine == "offline":
                require(all(type(x) is str for x in row))
    for i in range(len(steps)):
        public, hidden = [{encode(r[i]) for r in data[k]} for k in ("cases", "hidden")]
        require(len(public) >= 2 and len(hidden - public) >= 2, "Supply two distinct unseen inputs per stage.")
    data["edges"] = [[i-1, i] for i in range(1, len(steps))]
    return data


def build(engine, step, pairs, work):
    if engine == "offline":
        return {"operation": step["work"]}
    import jinja_dag
    if engine == "native":
        from jinja_chat import verify_route
        verify_route("chatgpt")
    out = jinja_dag.run_plan(json.dumps(dict(steps=[step], cases=pairs)), work, MODEL,
                             "astra" if engine == "astra" else None, step["effort"], publish_result=False)
    return {p.name: p.read_text(encoding="utf8") for p in out.iterdir()}


def evaluate(engine, artifact, values):
    if engine == "offline":
        op = artifact["operation"]
        require(op in OPS)
        return [x[::-1] if op == "reverse" else " ".join(x.split()) if op == "spaces"
                else getattr(x, OPS[op])() for x in values]
    import jinja_dag
    home = jinja_dag.packer_home()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        mapping = json.loads(artifact["alias_map.json"])["tasks"]["forward"]
        name, = mapping.values()
        require(name.isidentifier())
        for file in ("plan.json", "alias_map.json"):
            (root/file).write_text(artifact[file], encoding="utf8")
        (root/name).mkdir()
        (root/name/"worker.py").write_text(artifact[name+".py"], encoding="utf8")
        results = []
        for x in values:
            (root/"in.json").write_bytes(encode({"source": x}))
            proc = subprocess.run([home/".venv/Scripts/python.exe", "-B", home/"glue.py",
                "--spec", root/"plan.json", "--alias-map", root/"alias_map.json",
                "--handlers-dir", root, "--isolated", "--input-json", root/"in.json"],
                cwd=home, capture_output=True, timeout=90)
            require(proc.returncode == 0, "Isolated integration failed.")
            results.append(json.loads(proc.stdout)["result_1"])
        return results


def cold(bundle, plan):
    rows = plan["cases"] + plan["hidden"]
    values = [row[0] for row in rows]
    if plan["engine"] == "offline":
        child = subprocess.run([sys.executable, "-I", "-B", "-S", Path(__file__).resolve(), "_apply"],
                               input=encode([bundle, values]), capture_output=True, timeout=15)
        require(child.returncode == 0, "Cold start failed.")
        values = json.loads(child.stdout)
    else:
        for artifact in bundle:
            values = evaluate(plan["engine"], artifact, values)
    require(encode(values) == encode([r[-1] for r in rows]), "Cold verification failed.")


def atomic(path, data):
    if data is None:
        path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def state_dir(root):
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home()/".local"/"state")
    return base/"JinjaForge"/digest(os.path.normcase(str(root)).encode())


def run(root, action, plan=None, interrupt=None, builder=build):
    root = Path(root).resolve(strict=True)
    out = root/"forge-result.json"
    require(not out.is_symlink() and (not out.exists() or out.is_file() and out.stat().st_size <= 8388608))
    folder = state_dir(root)
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder/"journal.sqlite", timeout=.25)) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS run(plan BLOB, fingerprint TEXT, original BLOB, baseline TEXT, result TEXT, phase TEXT);
        CREATE TABLE IF NOT EXISTS stages(i INTEGER PRIMARY KEY, dependency TEXT, hash TEXT, data BLOB);
        CREATE TABLE IF NOT EXISTS events(i INTEGER, status TEXT, elapsed_ms INTEGER, code INTEGER);
        """)
        # A separate connection lock survives journal commits and is released on process death.
        with closing(sqlite3.connect(folder/"guard.sqlite", timeout=.25)) as lock:
            lock.execute("BEGIN IMMEDIATE")
            def current():
                return out.read_bytes() if out.exists() else None
            row = db.execute("SELECT * FROM run").fetchone()
            if plan is not None:
                require(not row or row[-1] == "rolled_back", "Existing run. Use resume, verify or rollback.")
                raw, before = encode(plan), current()
                with db:
                    for table in ("run", "stages", "events"):
                        db.execute("DELETE FROM "+table)
                    db.execute("INSERT INTO run VALUES(?,?,?,?,?,?)",
                               (raw,digest(raw),before,digest(before),None,"running"))
                row = db.execute("SELECT * FROM run").fetchone()
            require(row, "No Forge run in this workspace.")
            raw, fingerprint, before, baseline, result, phase = row
            require(digest(raw) == fingerprint and digest(before) == baseline, "Journal damaged. No files changed.")
            plan = json.loads(raw)
            def receipt():
                return dict(version=VERSION, phase=db.execute("SELECT phase FROM run").fetchone()[0],
                            stages=len(plan["steps"]), engine=plan["engine"],
                            events=list(db.execute("SELECT * FROM events ORDER BY rowid")),
                            output=digest(current()) if plan["engine"] == "offline" else "private")
            if action == "status":
                return receipt()
            require(digest(current()) in (baseline,result), "External artifact change. Preserve it before continuing.")
            if action == "rollback":
                atomic(out, before)
                require(digest(current()) == baseline, "Restore failed.")
                with db:
                    db.execute("UPDATE run SET phase='rolled_back'")
                return receipt()
            require(phase != "rolled_back", "Already rolled back.")
            chain, bundle = fingerprint, []
            for i, step in enumerate(plan["steps"]):
                cached = db.execute("SELECT dependency,hash,data FROM stages WHERE i=?", (i,)).fetchone()
                if cached and cached[0] == chain and digest(cached[2]) == cached[1]:
                    content = cached[2]
                else:
                    require(action not in ("verify","apply"), "Checkpoint damaged. Use resume.")
                    with db:
                        db.execute("DELETE FROM stages WHERE i>=?", (i,))
                        db.execute("UPDATE run SET phase='running'")
                    pairs = [r[i:i+2] for r in plan["cases"]]
                    tests = pairs+[r[i:i+2] for r in plan["hidden"]]
                    failures = db.execute("SELECT count(*) FROM events WHERE i=? AND status='defect'",(i,)).fetchone()[0]
                    require(failures < 3, "Repair limit reached. Roll back and revise the contract.")
                    while failures < 3:
                        start = time.monotonic()
                        status = "aborted"
                        try:
                            with tempfile.TemporaryDirectory() as tmp:
                                artifact = builder(plan["engine"], step, pairs, Path(tmp))
                            observed = evaluate(plan["engine"], artifact, [p[0] for p in tests])
                            if encode(observed) == encode([p[1] for p in tests]):
                                content = encode(artifact)
                                db.execute("INSERT INTO stages VALUES(?,?,?,?)", (i,chain,digest(content),content))
                                status = "accepted"
                                break
                            failures += 1
                            status = "defect"
                        finally:
                            with db:
                                db.execute("INSERT INTO events VALUES(?,?,?,?)",
                                    (i,status,round((time.monotonic()-start)*1000),int(status!="accepted")))
                    else:
                        raise RuntimeError("Repair limit reached. Dependency blocked.")
                bundle.append(json.loads(content))
                chain = digest(chain.encode()+content)
                if interrupt == i+1:
                    raise RuntimeError("Synthetic interruption. Resume from checkpoint.")
            payload = encode(dict(version=VERSION, engine=plan["engine"], pipeline=bundle))
            require(len(payload) <= 8388608)
            cold(bundle, plan)
            if action in ("verify","apply"):
                require(phase == "verified" and digest(current()) == result == digest(payload), "Output mismatch.")
            elif phase != "verified" or current() != payload:
                require(digest(current()) in (baseline,result), "Concurrent output edit.")
                with db:
                    db.execute("UPDATE run SET phase='publishing',result=?", (digest(payload),))
                atomic(out, payload)
                require(current() == payload)
                with db:
                    db.execute("UPDATE run SET phase='verified'")
            return payload if action == "apply" else receipt()


def command(root, arg, effort="medium", pause=0):
    try:
        if not arg:
            return "/forge demo | run PLAN.json | status | resume | verify | apply INPUT.json | rollback"
        if arg == "doctor":
            import importlib.util
            import jinja_runtime as rt
            return json.dumps(dict(version=VERSION, python=sys.version.split()[0],
                powershell=bool(shutil.which("pwsh") or shutil.which("powershell")),
                codex=bool(shutil.which("codex")), wsl=bool(shutil.which("wsl")),
                dag=(rt.component("DAG_PACKER_HOME","dag-packer")/".venv/Scripts/python.exe").exists(),
                proxy=any(rt.verified(p) for p in [8787,int(os.getenv("JINJA_SIDECAR_PORT","8788")),8789]),
                packages={k:bool(importlib.util.find_spec(k)) for k in ("rich","yaml","prompt_toolkit")}))
        plan = None
        if arg.startswith("apply "):
            path = Path(root)/arg[6:].strip('"')
            require(path.stat().st_size <= 128000)
            values = json.loads(path.read_text(encoding="utf-8-sig"))
            require(isinstance(values, list) and 1 <= len(values) <= 128)
            payload = json.loads(run(root, "apply"))
            for stage in payload["pipeline"]:
                values = evaluate(payload["engine"], stage, values)
            # Never echo application data into the terminal or Jinja history.
            target = Path(root)/"forge-values.local.json"
            with target.open("xb") as stream:
                stream.write(encode(values))
            return "Saved forge-values.local.json"
        if arg.startswith("run "):
            path = Path(root)/arg[4:].strip('"')
            require(path.stat().st_size <= 128000)
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data,dict) and data.get("engine")=="workspace":
                import forge_workspace
                return json.dumps(forge_workspace.run(root,"run",data,effort,pause))
            plan = compile_plan(data, effort)
        elif arg in ("demo","demo-cut"):
            plan = compile_plan(demo(),effort)
        else:
            require(arg in ("resume","status","verify","rollback"))
        if (Path(root)/".jinja-forge"/"workspace.sqlite").exists():
            import forge_workspace
            status=forge_workspace.run(root,"status")
            if status["phase"]!="rolled_back":
                require(plan is None,"Roll back the workspace before starting another run.")
                return json.dumps(forge_workspace.run(root,arg,pause=pause))
            if plan is None and not (state_dir(Path(root).resolve())/"journal.sqlite").exists():
                return json.dumps(forge_workspace.run(root,arg))
        return json.dumps(run(root,arg,plan,1 if arg=="demo-cut" else None))
    except RuntimeError:
        raise
    except Exception as error:
        raise RuntimeError("Forge stopped safely ("+type(error).__name__+"). Check /doctor and /forge status.") from None


if __name__ == "__main__":
    if sys.argv[1:] == ["_apply"]:
        stages, xs = json.load(sys.stdin.buffer)
        for stage in stages:
            xs = evaluate("offline",stage,xs)
        print(json.dumps(xs))
    else:
        try:
            args=sys.argv[1:]
            pause=0
            if args[:1]==["--pause-after"]:
                pause=int(args[1])
                args=args[2:]
            print(command(Path.cwd()," ".join(args),pause=pause))
        except RuntimeError as exc:
            sys.exit(str(exc))
