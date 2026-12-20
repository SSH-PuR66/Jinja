import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import forge_workspace as fw
import jinja_middleware
import jinja_runtime


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.plan=dict(engine="workspace",tests=["test_case.py"],steps=[
            dict(work="fix A",targets=["a.py","b.py"],verify=["pytest","test_case.py"]),
            dict(work="fix C",targets=["c.py"],context=["a.py"],verify=["python","test_case.py"])])
        (self.root/"a.py").write_bytes(b"x=0\r\n")
        (self.root/"test_case.py").write_bytes(b"assert True")
        self.initial=fw.hashes(fw.read(self.root,["a.py","b.py","c.py","test_case.py"]))

    def worker(self,step,files,attempt):
        return {k:"x=1" for k in step["targets"]}

    def verify(self,folder,files,cmd):
        return int(files["a.py" if cmd[0]=="pytest" else "c.py"]!="x=1")

    def test_resume_and_restore(self):
        first=fw.run(self.root,"run",self.plan,pause=1,worker=self.worker,verify=self.verify)
        self.assertEqual(first["phase"],"interrupted")
        self.assertEqual(self.initial,fw.hashes(fw.read(self.root,self.initial)))
        final=fw.run(self.root,"resume",worker=self.worker,verify=self.verify)
        self.assertEqual([e[:3] for e in final["events"]],[[1,"red",1],[1,"green",0],[2,"red",1],[2,"green",0]])
        self.assertEqual(fw.run(self.root,"verify",verify=self.verify)["phase"],"verified")
        self.assertNotIn("-EncodedCommand",(self.root/".jinja-forge/coordinate.ps1").read_text())
        fw.run(self.root,"rollback")
        self.assertEqual(self.initial,fw.hashes(fw.read(self.root,self.initial)))

    def test_repairs_block_dependencies(self):
        calls=[]
        def broken(step,files,attempt):
            calls.append(attempt)
            return {k:"x=0" for k in step["targets"]}
        with self.assertRaisesRegex(RuntimeError,"limit"):
            fw.run(self.root,"run",self.plan,worker=broken,verify=self.verify)
        self.assertEqual(calls,[1,2,3])
        self.assertEqual(fw.run(self.root,"status")["phase"],"rolled_back")
        self.assertEqual(self.initial,fw.hashes(fw.read(self.root,self.initial)))

    def test_publication_failure(self):
        original=fw.atomic
        def fail_once(path,data):
            if path.name=="b.py" and data:
                raise OSError
            original(path,data)
        with patch.object(fw,"atomic",fail_once),self.assertRaises(OSError):
            fw.run(self.root,"run",self.plan,worker=self.worker,verify=self.verify)
        self.assertEqual(self.initial,fw.hashes(fw.read(self.root,self.initial)))

    def test_traversal_and_test_overwrite(self):
        for name in ("../other.py","C:/other.py","test_case.py","credentials.py"):
            self.plan["steps"][0]["targets"]=[name]
            with self.assertRaises(RuntimeError):
                fw.validate(self.root,self.plan,"medium")

    def test_tamper(self):
        fw.run(self.root,"run",self.plan,pause=1,worker=self.worker,verify=self.verify)
        (self.root/"test_case.py").write_bytes(b"pass")
        with self.assertRaisesRegex(RuntimeError,"changed"):
            fw.run(self.root,"resume",worker=self.worker,verify=self.verify)

    def test_priority(self):
        with patch.object(jinja_runtime,"_cached",(0,None)),patch.object(jinja_runtime,"verified",side_effect=[False,False,True]):
            self.assertTrue(jinja_runtime.resolve().endswith(":8789"))

    def test_batch_preset(self):
        import jinja_proxy as client
        preset={"astra_pool":{"felo":{"entry":{"type":"responses_api","base_url":"https://example.invalid"},
                                     "billing":"trial","env":"TEST_ROUTE"}}}
        with patch.object(client,"presets",return_value=preset),patch.object(client,"load_routes",return_value={"astra_pool":[]}),patch.object(client,"save_routes",return_value="saved") as save:
            client.add_preset("astra_pool","felo --batch")
            row=save.call_args.args[0]["astra_pool"][0]
            self.assertEqual((row["type"],row["model_id"],row["wire_api"]),("felo","gpt-6.3-astra:batch","responses"))
            self.assertNotIn("base_url",row)

    def test_preflight(self):
        for rule in (dict(pattern="a"),dict(name="special",pattern="a",target_lane="alt_pool",action="route",send_original_unmodified=True)):
            self.assertEqual(jinja_middleware.check({"preflight_routes":[rule]})["preflight_routes"],[rule])
        with self.assertRaises(RuntimeError):
            jinja_middleware.check({"preflight_routes":[dict(pattern="a",action="route")]})


    def test_repair_contract_then_resume(self):
        def retry(step,files,attempt):
            if attempt==1:
                raise fw.InvalidImplementation()
            return self.worker(step,files,attempt)
        report=fw.run(self.root,"run",self.plan,worker=retry,verify=self.verify)
        self.assertEqual(report["phase"],"verified")
        self.assertEqual(sum(e[1]=="contract_defect" for e in report["events"]),2)

    def test_missing_dependency(self):
        self.plan["steps"][0]["context"]=["c.py"]
        with self.assertRaisesRegex(RuntimeError,"Context"):
            fw.validate(self.root,self.plan,"medium")

    def test_no_empty_unittest_success(self):
        import subprocess, sys
        for name in ("empty","missing"):
            (self.root/"empty.py").write_text("pass")
            result=subprocess.run([sys.executable,"-B","-c",fw._UNIT_RUNNER,name],cwd=self.root,capture_output=True)
            self.assertEqual(result.returncode,3)
