import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import jinja_chat as chat
import jinja_tasks as jobs
import jinja_dag as dag
import jinja_proxy as proxy


class Workstation(unittest.TestCase):
    def test_checkpoints(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, LOCALAPPDATA=root):
            calls = []
            def run(step, record):
                calls.append(step)
                record("commandExecution", 7, 42)
                if len(calls) == 2:
                    raise KeyboardInterrupt
                return step
            args = ("astra", Path(root), "m", ["first", "second"], run)
            with self.assertRaises(KeyboardInterrupt):
                jobs.execute(*args)
            with self.assertRaises(RuntimeError):
                jobs.execute("alt", *args[1:], resume=True)
            self.assertEqual(jobs.execute(*args, resume=True), "second")
            self.assertEqual(calls, ["first", "second", "second"])
            self.assertIn("exit 7 42 ms", jobs.history("astra"))
            self.assertIn("exit 130", jobs.history("astra"))
            self.assertNotIn("second", jobs.history("astra"))

    def test_native_tools(self):
        transcript = [{"id": 1}, {"id": 2, "result": {"thread": {"id": "w"}}},
                      {"id": 3, "result": {"turn": {"id": "t"}}}]
        for kind in ("commandExecution", "fileChange", "collabAgentToolCall", "agentMessage"):
            transcript.append({"method": "item/completed", "params": {"threadId": "w",
                "item": {"type": kind, "id": "a", "text": "ok", "exitCode": 0, "durationMs": 9}}})
        transcript.append({"method": "turn/completed", "params": {"threadId": "w", "turn": {"status": "completed"}}})
        with patch.object(chat.jinja_stream.sp, "Popen") as popen:
            proc = popen.return_value
            proc.stdout = io.BytesIO("\n".join(map(json.dumps, transcript)).encode())
            proc.stderr = io.BytesIO()
            got = []
            chat.jinja_stream.stream("chatgpt", "m", "test", None, [], None, None,
                workspace=Path.cwd(), record=lambda *args: got.append(args))
            self.assertEqual(len(got), 3)
            self.assertEqual(got[0], ("commandExecution", 0, 9))
            self.assertEqual(json.loads(proc.stdin.write.call_args.args[0])["params"]["effort"], "medium")

    def test_history_retry(self):
        for code in ("timeout", "server_error", "transport"):
            state = {"history": []}
            with patch.object(proxy, "stream", side_effect=[proxy.ProxyError("lost", code), ("done", {})]), patch.object(chat.time, "sleep"):
                chat.ask_lane("hello", state, "astra_pool", routing="strict")
                self.assertEqual([m["content"] for m in state["history"]], ["hello", "done"])

    def test_worker(self):
        script = Path(dag.__file__).with_name("jinja_route.ps1").read_text()
        for flag in ("features.memories=false", "memories.use_memories=false",
                     "memories.generate_memories=false", "memories.dual_write=false",
                     "memories.disable_on_external_context=true"):
            self.assertIn(flag, script)
        for name in ("memories", "memories_v2"):
            def dirty(*args):
                home = Path(args[-1])
                self.assertFalse(list(home.iterdir()))
                (home / name).mkdir()
            with patch.object(dag, "_generate", side_effect=dirty), self.assertRaises(RuntimeError):
                dag.generate("task", Path.cwd(), "m")

    def test_plans_use_same_codex_backend_across_tabs(self):
        import test_jinja_lanes as lanes
        harness = lanes.Lanes("test_auto_is_opt_in_with_independent_history")
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        other = harness.base / "second"
        other.mkdir()
        with patch.dict(os.environ, LOCALAPPDATA=str(harness.base)), patch.object(chat, "work", return_value="ok") as backend:
            output, _ = harness.session(
                f"/cd {harness.base}", '/plan ["one","two"]', "/alt", f"/cd {other}",
                "/work three", "/chatgpt", "/work four", "/grants", "/work five",
                "/auto", "/work six", "/history")
            self.assertEqual([call.args[1] for call in backend.call_args_list],
                             ["one", "two", "three", "four", "five", "six"])
            self.assertEqual({call.args[2] for call in backend.call_args_list}, {"gpt-6.3-astra"})
            self.assertIn("turn exit 0", output)

    def test_error_and_timeout_never_commit(self):
        import test_jinja_lanes as lanes
        harness = lanes.Lanes("test_auto_is_opt_in_with_independent_history")
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        for error in ({"type": "error", "code": "timeout"}, {"type": "response.failed"},
                      {"type": "response.completed", "response": {"model": "wrong"}}):
            with self.subTest(error=error), patch.object(chat.time, "sleep"):
                harness.server.answers["astra_pool"] = ["partial", error, "late"]
                state = {"history": []}
                with self.assertRaises(proxy.ProxyError):
                    chat.ask_lane("check", state, "astra_pool", routing="strict")
                self.assertEqual(state["history"], [])
                self.assertEqual(harness.server.calls[-1][1]["reasoning"]["effort"], "medium")
