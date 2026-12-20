"""Transactional, staged Python workspace changes with independent Linux verification."""
import ast
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
from contextlib import closing

from forge import atomic, digest, encode, LEVELS, require


def path_for(root, name):
    from jinja_dag import Toolkit
    require(isinstance(name,str) and name.endswith(".py") and len(name)<240)
    path=root
    for part in name.split("/"):
        require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*",part) and not part.endswith(".")
                and not Toolkit._private_name.search(part) and part.lower() not in Toolkit._protected)
        path=path/part
        require(not path.is_symlink() and not getattr(path,"is_junction",lambda:False)()
                and not getattr(os.path,"isreserved",lambda _:False)(part))
    require(path.parent.is_dir() and path.resolve().is_relative_to(root))
    require(not path.exists() or path.is_file() and path.stat().st_nlink==1 and path.stat().st_size<=128000)
    return path


def read(root,names):
    files={}
    for name in names:
        path=path_for(root,name)
        files[name]=path.read_bytes().decode("utf8") if path.exists() else None
    return files


def hashes(files):
    return {name:digest(value.encode("utf8") if value is not None else None) for name,value in files.items()}


def validate(root,plan,level):
    from jinja_dag import Toolkit
    require(set(plan)=={"engine","steps","tests"} and plan["engine"]=="workspace")
    require(isinstance(plan["tests"],list) and plan["tests"] and isinstance(plan["steps"],list)
            and 1<=len(plan["steps"])<=32)
    names=set(plan["tests"])
    sources=set()
    available=set()
    for step in plan["steps"]:
        require(set(step)<={"work","targets","context","verify","effort"} and step.setdefault("effort",level) in LEVELS)
        require(isinstance(step["work"],str) and step["work"].strip() and not Toolkit._sensitive.search(step["work"]))
        require(isinstance(step["targets"],list) and step["targets"] and isinstance(step.setdefault("context",[]),list))
        require(len(set(step["targets"]))==len(step["targets"]))
        require(all(n in available or path_for(root,n).is_file() for n in step["context"]),
                "Context must already exist or be produced by an earlier stage.")
        available.update(step["targets"])
        sources.update(step["targets"]+step["context"])
        cmd=step["verify"]
        require(isinstance(cmd,list) and cmd and all(isinstance(x,str) and re.fullmatch(r"[-a-zA-Z0-9_/.:=]+",x) for x in cmd))
        if cmd[:2]==["python","-m"]:
            cmd=cmd[2:]
        require(cmd and (cmd[0] in ("unittest","pytest") or
                         cmd[0]=="python" and len(cmd)>1 and cmd[1] in names))
        step["verify"]=cmd
    require(not names & sources and len(names|sources)<=128 and len({n.casefold() for n in names|sources})==len(names|sources))
    files=read(root,sorted(names|sources))
    require(all(files[n] is not None for n in names))
    require(all(not Toolkit._sensitive.search(v or "") for v in files.values()),"Sensitive file excluded.")
    return files


class InvalidImplementation(RuntimeError):
    """A completed model answer failed the file contract."""


def propose(step,files,attempt):
    import jinja_dag, jinja_proxy
    home=jinja_dag.packer_home()
    url=urlsplit(jinja_proxy.endpoint())
    require(url.hostname=="127.0.0.1" and url.port,"Expected local worker proxy.")
    payload=dict(work=step["work"],effort=step["effort"],attempt=attempt,targets=step["targets"],
                 source={n:files[n] or "" for n in step["targets"]+step["context"]})
    result=subprocess.run([home/".venv/Scripts/python.exe","-B",home/"workspace_worker.py","--alias-style","dto"],
                          input=encode(payload),capture_output=True,cwd=home,
                          env=dict(os.environ,JINJA_WORKER_PORT=str(url.port)))
    if result.returncode==3:
        raise InvalidImplementation("Worker output was not a complete source mapping.")
    require(result.returncode==0,"Isolated Astra dispatch failed. No project changes committed.")
    return json.loads(result.stdout)


def linux_path(path):
    if os.name!="nt":
        return str(path)
    return "/mnt/"+path.drive[0].lower()+"/"+path.as_posix()[3:]


# Exit 3 distinguishes an invalid acceptance suite from a failing assertion.
_UNIT_RUNNER = """
import sys, unittest
suite = unittest.main(module=None,argv=["unittest",*sys.argv[1:]],exit=False)
result=suite.result
if not result or result.testsRun<=len(result.skipped) or any(type(t).__name__=="_FailedTest" for t,_ in result.errors):
    sys.exit(3)
sys.exit(0 if result.wasSuccessful() else 1)
"""


def check(folder,files,cmd):
    """Read-only fixture tree, no home, network, provider environment or host checkout."""
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        tree=Path(scratch)/"work"
        for n,text in files.items():
            if text is not None:
                path=tree/n
                path.parent.mkdir(exist_ok=True,parents=True)
                path.write_bytes(text.encode())
        prefix=[Path(os.environ["SYSTEMROOT"])/"System32/wsl.exe","--exec"] if os.name=="nt" else []
        args=prefix+["/usr/bin/timeout","--kill-after=2","45","/usr/bin/bwrap","--unshare-all",
                     "--die-with-parent","--new-session","--cap-drop","ALL","--clearenv",
                     "--ro-bind","/usr/bin/python3","/usr/bin/python3","--ro-bind","/usr/lib","/usr/lib",
                     "--symlink","usr/lib","/lib","--symlink","usr/lib64","/lib64","--dev","/dev",
                     "--tmpfs","/tmp","--ro-bind",linux_path(tree),"/work","--chdir","/work"]
        if cmd[0]=="pytest":
            libs=Path(scratch)/"libs"
            libs.mkdir()
            for lib in ("pytest","_pytest","pluggy","packaging","iniconfig","pygments","py"):
                spec=importlib.util.find_spec(lib)
                if not spec:
                    continue
                path=Path(spec.origin)
                if path.name=="__init__.py":
                    shutil.copytree(path.parent,libs/lib,ignore=shutil.ignore_patterns("__pycache__"))
                else:
                    shutil.copyfile(path,libs/path.name)
            args+=["--ro-bind",linux_path(libs),"/libtest","--setenv","PYTHONPATH","/libtest",
                   "--setenv","PYTEST_DISABLE_PLUGIN_AUTOLOAD","1"]
        args+=["/usr/bin/python3","-B","-s"]
        if cmd[0]=="unittest":
            args+=["-c",_UNIT_RUNNER,*cmd[1:]]
        elif cmd[0]=="pytest":
            args+=["-m","pytest","-p","no:cacheprovider",*cmd[1:]]
        else:
            args+=cmd[1:]
        result=subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=60)
        require(result.returncode in (0,1),"Acceptance command or isolation failed.")
        return result.returncode


def write_files(root,targets,expected,desired):
    for n in sorted(targets):
        current=read(root,[n])[n]
        require(current in (expected[n],desired[n]),"External edit detected. Restore verified bytes first.")
        if current!=desired[n]:
            atomic(path_for(root,n),desired[n].encode() if desired[n] is not None else None)
    require(hashes(read(root,desired))==hashes(desired),"Workspace hash mismatch.")


def run(root,action,plan=None,level="medium",pause=0,worker=propose,verify=check):
    root=Path(root).resolve(strict=True)
    folder=root/".jinja-forge"
    require(not folder.is_symlink() and folder.resolve()==folder)
    folder.mkdir(exist_ok=True)
    for name in ("lock.sqlite","workspace.sqlite","coordinate.ps1"):
        p=folder/name
        require(not p.is_symlink() and (not p.exists() or p.is_file() and p.stat().st_nlink==1))
    with closing(sqlite3.connect(folder/"lock.sqlite",timeout=.2)) as lock, closing(sqlite3.connect(folder/"workspace.sqlite")) as db:
        lock.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS checkpoint(id INTEGER PRIMARY KEY, data BLOB, sha TEXT)")
        row=db.execute("SELECT data,sha FROM checkpoint WHERE id=1").fetchone()
        require(not row or digest(row[0])==row[1],"Workspace checkpoint damaged.")
        state=json.loads(row[0]) if row else {}
        def save(phase):
            state["phase"]=phase
            raw=encode(state)
            with db:
                db.execute("INSERT OR REPLACE INTO checkpoint VALUES(1,?,?)",(raw,digest(raw)))
        if plan is not None:
            require(not state or state["phase"]=="rolled_back","Existing workspace run. Use resume or rollback.")
            original=validate(root,plan,level)
            state=dict(plan=plan,original=original,files=original.copy(),completed=0,events=[],attempts={})
            save("running")
            launcher=str(Path(__file__).resolve().with_name("forge.ps1")).replace("'","''")
            script=("param([ValidateSet('resume','status','verify','rollback')][string]$Action='resume')\n"
                    "$ErrorActionPreference = 'Stop'\nPush-Location (Split-Path $PSScriptRoot -Parent)\n"
                    "try {\n    & '"+launcher+"' -Action $Action\n    $code = $LASTEXITCODE\n"
                    "} finally { Pop-Location }\nexit $code\n")
            atomic(folder/"coordinate.ps1",script.encode("utf8"))
        require(state,"No workspace run.")
        plan,original,files=state["plan"],state["original"],state["files"]
        targets={n for step in plan["steps"] for n in step["targets"]}
        def status():
            return {k:state[k] for k in ("phase","completed","events")}
        def rollback():
            current=read(root,original)
            require(all(current[n] in (original[n],files[n]) if n in targets else current[n]==original[n]
                        for n in current),"External edit detected. Workspace left untouched.")
            save("restoring")
            write_files(root,targets,files,original)
            save("rolled_back")
        if action=="status":
            return status()
        if action=="rollback" or state["phase"]=="restoring":
            rollback()
            return status()
        require(state["phase"]!="rolled_back","Run already rolled back.")
        if state["phase"]=="verified":
            require(hashes(read(root,files))==hashes(files),"Workspace changed since verification.")
            for step in plan["steps"]:
                require(verify(folder,files,step["verify"])==0,"Verification failed.")
            return status()
        require(action!="verify","Resume before verifying.")
        if state["phase"]!="publishing":
            require(hashes(read(root,original))==hashes(original),"Workspace changed during staging.")
        try:
            for index in range(state["completed"],len(plan["steps"])):
                step=plan["steps"][index]
                key=str(index)
                start=time.monotonic()
                def event(kind,code):
                    state["events"].append([index+1,kind,code,round((time.monotonic()-start)*1000)])
                red=verify(folder,files,step["verify"])
                event("red",red)
                require(red==1,"Acceptance suite must fail before implementation.")
                while state["attempts"].get(key,0)<3:
                    start=time.monotonic()
                    attempt=state["attempts"].get(key,0)+1
                    state["attempts"][key]=attempt
                    save("running")
                    try:
                        edits=worker(step,files,attempt)
                    except InvalidImplementation:
                        event("contract_defect",1)
                        save("running")
                        continue
                    require(isinstance(edits,dict) and set(edits)==set(step["targets"]),"Unexpected file set.")
                    candidate={**files,**edits}
                    require(hashes(read(root,original))==hashes(original),"Harness or project changed.")
                    code=1
                    try:
                        from jinja_dag import Toolkit
                        for text in edits.values():
                            require(isinstance(text,str) and len(text.encode())<=128000 and not Toolkit._sensitive.search(text))
                            ast.parse(text)
                        code=next((1 for prev in plan["steps"][:index+1] if verify(folder,candidate,prev["verify"])),0)
                    except SyntaxError:
                        pass
                    event("green" if code==0 else "defect",code)
                    if not code:
                        files=state["files"]=candidate
                        state["completed"]=index+1
                        save("running")
                        break
                    save("running")
                else:
                    raise RuntimeError("Repair limit reached.")
                if pause==index+1:
                    save("interrupted")
                    return status()
            if state["phase"]!="publishing":
                require(hashes(read(root,original))==hashes(original),"Workspace changed during verification.")
            # On crash recovery never publish from a stale staged success.
            if state["phase"]=="publishing" or state["phase"]=="interrupted":
                for step in plan["steps"]:
                    require(verify(folder,files,step["verify"])==0,"Recovered files failed acceptance.")
            save("publishing")
            write_files(root,targets,original,files)
            save("verified")
            return status()
        except KeyboardInterrupt:
            if state["phase"]=="publishing":
                rollback()
            else:
                save("interrupted")
            raise
        except Exception:
            rollback()
            raise
