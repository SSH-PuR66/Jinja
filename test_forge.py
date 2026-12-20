import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
import forge as f


class ForgeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        env = patch.dict(os.environ, LOCALAPPDATA=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.out = self.root/"forge-result.json"
        self.plan = f.compile_plan(f.demo(), "medium")

    def test_interrupt_each_boundary(self):
        for i in range(1,4):
            self.out.write_bytes(b"existing")
            with self.assertRaisesRegex(RuntimeError,"interruption"):
                f.run(self.root,"demo",self.plan,i)
            self.assertEqual(self.out.read_bytes(),b"existing")
            self.assertEqual(len(f.run(self.root,"resume")["events"]),3)
            self.assertEqual(f.run(self.root,"verify")["phase"],"verified")
            f.run(self.root,"rollback")
            self.assertEqual(self.out.read_bytes(),b"existing")

    def test_corruption(self):
        f.run(self.root,"demo",self.plan)
        with closing(sqlite3.connect(f.state_dir(self.root)/"journal.sqlite")) as db, db:
            db.execute("UPDATE stages SET data=? WHERE i=1",(b"bad",))
        with self.assertRaises(RuntimeError):
            f.run(self.root,"verify")
        self.assertEqual([r[0] for r in f.run(self.root,"resume")["events"]],[0,1,2,1,2])

    def test_external_edit(self):
        f.run(self.root,"demo",self.plan)
        self.out.write_bytes(b"manual")
        for a in ("rollback","resume","verify"):
            with self.assertRaises(RuntimeError):
                f.run(self.root,a)
        self.assertEqual(self.out.read_bytes(),b"manual")

    def test_mutant(self):
        def mutant(engine,step,pairs,work):
            self.assertEqual(len(pairs),2)
            return {"operation":"reverse"}
        for action,plan in [("demo",self.plan),("resume",None)]:
            with self.assertRaisesRegex(RuntimeError,"limit"):
                f.run(self.root,action,plan,builder=mutant)
        self.assertEqual([e[0] for e in f.run(self.root,"status")["events"]],[0]*3)
        self.assertFalse(self.out.exists())

    def test_unseen(self):
        # Both visible examples are already free of whitespace at their ends.
        plan = f.compile_plan(f.demo(1,["trim"]), "medium")
        plan["cases"] = [["a","a"],["b","b"]]
        seen = []
        def repair(engine,step,pairs,work):
            seen.append(pairs)
            return {"operation":"reverse" if len(seen)<3 else "trim"}
        r = f.run(self.root,"demo",plan,builder=repair)
        self.assertEqual([e[-1] for e in r["events"]],[1,1,0])
        self.assertEqual(seen,[plan["cases"]]*3)
        self.assertNotIn("trim",json.dumps(r))

    def test_effort(self):
        for effort in f.LEVELS:
            p = f.demo()
            p["steps"][1]["effort"] = effort
            self.assertEqual(f.compile_plan(p,"low")["steps"][1]["effort"],effort)

    def test_seed_properties(self):
        for seed in range(50):
            for op in f.OPS:
                plan = f.demo(seed,[op])
                self.assertEqual(f.evaluate("offline",{"operation":op},[x for x,y in plan["hidden"]]),
                                 [y for x,y in plan["hidden"]])

    def test_closed_schema(self):
        plan = f.demo()
        plan["steps"][0]["shell"] = "never"
        with self.assertRaises(RuntimeError):
            f.compile_plan(plan,"medium")
