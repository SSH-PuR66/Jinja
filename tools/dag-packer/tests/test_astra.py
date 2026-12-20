import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from astra_tasks import astra_base_url, desktop_source, discover, refine_source
from normalizer import build, read

ROOT = Path(__file__).resolve().parents[1]
HEALTH = {"build_id": "astra-local-test", "routes": [
    {"name": "demo", "lane": "astra_pool", "wire_api": "responses",
     "ready": True, "supported_reasoning_efforts": ["low", "medium", "high"]},
    {"name": "busy", "ready": False}]}


class Astra(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.spec = read(ROOT / "sample.json")
        self.spec["tasks"][1].update(target_file="adapter.py", anti_stub_cases=[
            {"input": {"text": "abc"}, "output": {"lines": ["abc"]}}])
        self.bundles = self.base / "bundles"
        self.mapping = self.base / "map.json"
        self.source = self.base / "spec.json"
        self.worker = self.base / "fake.py"
        self.log = self.base / "seen"
        self.command = ["powershell.exe", "-NoProfile", "-File", ROOT / "run_astra_tasks.ps1",
                        "-Spec", self.source, "-BundlesDir", self.bundles, "-AliasMap", self.mapping]

    def export(self):
        self.source.write_text(json.dumps(self.spec))
        subprocess.check_call([sys.executable, "-B", ROOT / "normalizer.py", self.source,
                               "--alias-style", "semantic", "--alias-map", self.mapping,
                               "--export-bundles", self.bundles])

    def invoke(self, *args):
        return subprocess.run([*self.command, *args], capture_output=True, text=True, timeout=150)

    def test_discovery(self):
        with patch("astra_tasks.http.client.HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.side_effect = [b'{"build_id":"other"}', json.dumps(HEALTH)]
            self.assertEqual(discover(None), ("http://127.0.0.1:8789", HEALTH["routes"][:1]))
            conn.return_value.request.assert_called_with("GET", "/health/routes")

    def test_desktop_lane_url(self):
        self.assertEqual(astra_base_url("http://127.0.0.1:8790/"),
                         "http://127.0.0.1:8790/lanes/astra_pool/v1")

    def test_desktop_stream(self):
        with patch("astra_tasks.http.client.HTTPConnection") as conn:
            client = conn.return_value
            response = client.getresponse.return_value
            response.status = 200
            headers = {"x-proxy-lane": "astra_pool", "x-proxy-route": "desktop",
                       "x-proxy-model": "gpt-6.3-astra", "x-proxy-effort": "ultra"}
            response.getheader.side_effect = headers.get
            response.__iter__.return_value = [
                b'data: {"type":"response.output_text.delta","delta":"abc"}',
                b'data: {"type":"response.completed"}']
            args = ("http://127.0.0.1:8790", "gpt-6.3-astra", "ultra", "task")
            self.assertEqual(desktop_source(*args), "abc")
            method, path, body, controls = client.request.call_args.args
            self.assertEqual((method, path), ("POST", "/lanes/astra_pool/v1/responses"))
            self.assertEqual(json.loads(body)["reasoning"], {"effort": "ultra"})
            self.assertNotIn("x-proxy-worker", controls)
            self.assertNotIn("x-proxy-routing", controls)
            response.__iter__.return_value = [b'data: {"type":"response.failed"}']
            with self.assertRaisesRegex(ValueError, "incomplete"):
                desktop_source(*args)
            headers["x-proxy-effort"] = "medium"
            with self.assertRaisesRegex(ValueError, "effort"):
                desktop_source(*args)

    def test_middleware_required(self):
        with patch("astra_tasks.http.client.HTTPConnection") as conn:
            r = conn.return_value.getresponse.return_value
            r.status = 200
            r.read.return_value = json.dumps(HEALTH)
            with self.assertRaisesRegex(RuntimeError, "middleware"):
                discover("http://127.0.0.1:8790", require_middleware=True)

    def test_second_stage(self):
        with patch("astra_tasks.http.client.HTTPConnection") as conn:
            client = conn.return_value
            r = client.getresponse.return_value
            r.status = 200
            r.getheader.return_value = "application/json"
            def reply(source):
                r.read.return_value = json.dumps({"choices": [{"finish_reason": "stop",
                    "message": {"content": source}}]})
            reply("def handle(): return 2")
            self.assertEqual(refine_source("def handle(): return 1+1", "worker.py"), "def handle(): return 2")
            conn.assert_called_with("127.0.0.1", 18766, timeout=600)
            method, path, body, headers = client.request.call_args.args
            self.assertEqual((method, path), ("POST", "/v1/chat/completions"))
            self.assertTrue(json.loads(body)["messages"][0]["content"].endswith("def handle(): return 1+1"))
            reply("original")
            self.assertIsNone(refine_source("original", "worker.py"))
            for value in ("YES", "NO", "", None):
                reply(value)
                with self.assertRaisesRegex(ValueError, "refiner"):
                    refine_source("original", "worker.py")
            r.status = 504
            client.getresponse.side_effect = [r, client.good]
            client.good.status = 200
            client.good.getheader.return_value = "text/event-stream"
            client.good.__iter__.return_value = [
                b'data: {"choices":[{"delta":{"content":"def handle(): return 2"},"finish_reason":"stop"}]}']
            self.assertEqual(refine_source("original", "worker.py"), "def handle(): return 2")
            self.assertFalse(json.loads(client.request.call_args.args[2])["stream"])
            client.getresponse.side_effect = [r, r]
            with self.assertRaisesRegex(ValueError, "504"):
                refine_source("original", "worker.py")

    def test_lane_discovery(self):
        with patch("astra_tasks.http.client.HTTPConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            row = {"name": "desktop", "status": "ready", "efforts": ["high"]}
            response.read.return_value = json.dumps({"build_id": "astra-local-test",
                "lanes": {"astra_pool": [row, {"status": "busy"}], "alt_pool": [row]}})
            self.assertEqual(discover(None), ("http://127.0.0.1:8790",
                                              [dict(row, lane="astra_pool")]))

    def test_probe(self):
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200 if self.path == "/health/routes" else 404)
                self.end_headers()
                self.wfile.write(json.dumps(HEALTH).encode())

            def log_message(self, *args):
                pass

        self.export()
        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            server.timeout = 15
            thread = threading.Thread(target=server.handle_request)
            thread.start()
            result = self.invoke("-ProxyUrl", f"http://127.0.0.1:{server.server_port}",
                                 "-DryRun", "-ProbeRoutes")
            thread.join()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("demo\tastra_pool\tresponses\tlow,medium,high", result.stdout)
        self.assertNotIn("busy", result.stdout)
        print(result.stdout)

    def fake(self, code):
        self.worker.write_text(f"""from pathlib import Path
import os, sys
home = Path(os.environ['CODEX_HOME'])
assert [p.name for p in home.iterdir()] == ['config.toml']
assert (home / 'config.toml').read_text().count('= false') == 2
with open({str(self.log)!r}, 'a') as f:
    print(home, file=f)
prompt = sys.stdin.read()
{code}
""")
        result = self.invoke("-WorkerCmd", self.worker)
        self.assertTrue(self.log.exists(), result.stderr)
        self.assertFalse(any(Path(line).exists() for line in self.log.read_text().splitlines()))
        return result

    def test_tamper(self):
        self.export()
        result = self.fake("Path('verify_worker.py').write_text('')")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("protected bundle changed", result.stderr)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)

    def test_retry_stitch(self):
        self.export()
        for path in self.bundles.rglob("*"):
            if path.name in ("verify_worker.py", "contract.json", "TASK.md"):
                for name in ("text", "lines", "count", "split", "count_lines"):
                    self.assertNotIn(name.encode(), path.read_bytes())
        result = self.fake("""
if Path('adapter.py').exists():
    expr = "p['input_envelope'].splitlines()" if 'challenge 1 failed' in prompt else (
        "['a',' ','b'] if p['input_envelope'] else []")
    Path('adapter.py').write_text("def handle(p): return {'batch_payload': " + expr + "}")
else:
    Path('worker.py').write_text("def handle(p): return {'graph_state': sum(bool(x.strip()) for x in p['batch_payload'])}")
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(set(self.log.read_text().splitlines())), 2)
        self.assertEqual(len(self.log.read_text().splitlines()), 3)
        initial = self.base / "input.json"
        initial.write_text(json.dumps({"text": "a\n \nb"}))
        self.assertEqual(subprocess.check_output([sys.executable, "-B", ROOT / "glue.py",
                         "--spec", self.source, "--input-json", initial, "--alias-map", self.mapping,
                         "--handlers-dir", self.bundles]).strip(), b'{"count": 2}')
        self.assertEqual(self.invoke("-WorkerCmd", self.worker, "-SkipPassing").stdout.count("skipped"), 2)

    def test_target_validation(self):
        for name in ("../x.py", "verify_worker.py", "contract.json", "CON.py", "a.exe"):
            self.spec["tasks"][1]["target_file"] = name
            with self.assertRaises(ValueError):
                build(self.spec)

    def test_powershell_behavior(self):
        self.spec["tasks"][1].update(target_file="double.ps1", verify_cmd=[
            "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
            "$ErrorActionPreference='Stop'; foreach ($n in 4,7) {"
            "if ((& ./double.ps1 $n) -ne 2*$n) { exit 1 }}"])
        self.export()
        target = next(self.bundles.rglob("double.ps1"))
        def check(code):
            result = subprocess.run([sys.executable, "-IB", target.parent / "verify_worker.py",
                                     "--isolated"], cwd=self.base, timeout=40)
            self.assertEqual(result.returncode, code)
        check(1)
        for body, code in [("8", 1), ("param([int]$n)\n$n*2", 0),
                           ("param( [int] $n )\n\n  $n * 2\n", 0)]:
            target.write_text(body)
            check(code)

    def test_artifact_targets(self):
        from glue import load_worker
        schema = {"required": ["output_manifest"]}
        for suffix in ("ps1", "c", "cpp", "h", "rs", "ts", "js", "json"):
            path = self.base / ("file." + suffix)
            expected = {"output_manifest": "sample"}
            path.write_text(json.dumps(expected) if suffix == "json" else "sample")
            handler = load_worker(self.base, ".", target=path.name, output=schema)
            self.assertEqual(handler(), expected)
