"""Local checkpoints. Store identifiers and outcomes, never prompts or output."""
import hashlib
import msvcrt
import json
import os
from pathlib import Path
import sqlite3
import time
from contextlib import closing


def database():
    root = Path(os.environ["LOCALAPPDATA"]) / "Jinja"
    root.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(root / "tasks.sqlite3", isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, step INTEGER, running INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS events (tab TEXT, job TEXT, step INTEGER, kind TEXT, code INTEGER, ms INTEGER)")
    return db


def history(tab):
    with closing(database()) as db:
        rows = db.execute("SELECT job,step,kind,code,ms FROM events WHERE tab=? ORDER BY rowid DESC LIMIT 40", (tab,))
        return "\n".join(f"{job[:8]} step {i+1} {kind} exit {code if code is not None else '-'} {ms if ms is not None else '-'} ms"
                         for job, i, kind, code, ms in rows) or "No executions in this tab."


def execute(tab, folder, model, steps, run, resume=False):
    if not isinstance(steps, list) or not steps or not all(isinstance(s, str) and s.strip() for s in steps):
        raise RuntimeError("Use a JSON array of nonempty task strings.")
    job = hashlib.sha256(json.dumps([tab, str(folder.resolve()), model, steps]).encode()).hexdigest()
    with closing(database()) as db, (Path(os.environ["LOCALAPPDATA"]) / "Jinja" / job).open("a+b") as lock:
        # The OS drops the byte lock even on process termination.
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise RuntimeError("This plan is already running.") from None
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT step,running FROM jobs WHERE id=?", (job,)).fetchone()
        if resume and not row:
            raise RuntimeError("No matching checkpoint for this tab, folder, model and plan.")
        if row and not resume and row[0] < len(steps):
            raise RuntimeError("Unfinished task. Review partial changes before /resume.")
        start = row[0] if resume else 0
        if start == len(steps):
            return "Already complete."
        db.execute("INSERT OR REPLACE INTO jobs VALUES(?,?,1)", (job, start))
        db.commit()
        answers = []
        try:
            for i in range(start, len(steps)):
                def record(kind, code, ms):
                    db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)", (tab, job, i, kind, code, ms))
                began = time.monotonic()
                code = 1
                try:
                    answers.append(run(steps[i], record))
                    code = 0
                except KeyboardInterrupt:
                    code = 130
                    raise
                finally:
                    record("turn", code, round(1000 * (time.monotonic()-began)))
                db.execute("UPDATE jobs SET step=? WHERE id=?", (i+1, job))
            return "\n".join(answers)
        finally:
            db.execute("UPDATE jobs SET running=0 WHERE id=?", (job,))
