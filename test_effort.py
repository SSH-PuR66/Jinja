import json
from pathlib import Path
import unittest
from unittest.mock import patch

import jinja_chat as chat
import jinja_dag as dag
import jinja_effort as ef
import jinja_proxy as proxy
import jinja_runtime as runtime
import test_jinja_lanes as fixtures


class EffortTests(unittest.TestCase):
    def setup_session(self):
        harness = fixtures.Lanes("test_auto_is_opt_in_with_independent_history")
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        return harness

    def test_picker_and_direct(self):
        with patch.object(ef.sys.stdin, "isatty", return_value=True), patch.object(
                ef.sys.stdout, "isatty", return_value=True), patch.object(ef, "choice", return_value="max") as choose:
            self.assertEqual(ef.choose("", "high", ef.LEVELS, chat.console, chat.mint), "max")
            self.assertEqual([k for k, _ in choose.call_args.kwargs["options"]], list(ef.LEVELS))
            self.assertEqual(choose.call_args.kwargs["default"], "high")
        self.assertEqual(ef.choose("default", "high", ef.LEVELS, None, None), "medium")
        with self.assertRaisesRegex(RuntimeError, "medium"):
            ef.choose("ultra", "medium", ("medium",), None, None)

    def test_tab_headers_and_continuations(self):
        h = self.setup_session()
        with patch.object(chat, "work", return_value="ok") as work, patch.dict(dag.os.environ, LOCALAPPDATA=str(h.base)):
            screen, _ = h.session("/effort xhigh", "one", "/alt", "/effort high", "two",
                                  "/astra", "/work check", "three", "/new", "four", "/effort default", "five")
            self.assertEqual(work.call_args.args[-1], "xhigh")
        self.assertIn("Astra Pool (gpt-6.3-astra) · xhigh", screen)
        self.assertEqual([b["reasoning"]["effort"] for _, b in h.server.calls],
                         ["xhigh", "high", "xhigh", "xhigh", "medium"])

    def test_all_wire_payloads(self):
        h = self.setup_session()
        for v in ef.LEVELS:
            proxy.stream("astra_pool", [{"role":"user","content":"test"}], lambda x:None, effort=v, routing="strict")
            b = h.server.calls[-1][1]
            if v == "persistent":
                self.assertEqual(b["reasoning"], {"experimental":{"persistent":{"deadline":"24h"}}})
                self.assertEqual(b["tools"], [{"type":"clock"}])
            else:
                self.assertEqual(b["reasoning"], {"effort":v})
                self.assertNotIn("tools", b)
            self.assertNotIn("previous_response_id", b)

    def test_native_error_forgets_thread(self):
        h = self.setup_session()
        with patch.object(chat, "ask", side_effect=[("first","ok"),RuntimeError("rejected"),("new","done")]) as ask:
            h.session("/chatgpt", "one", "two", "three")
            self.assertEqual([call.args[1] for call in ask.call_args_list], [None,"first",None])

    def test_rejection_and_interruption_discard(self):
        h = self.setup_session()
        for event in ("response.failed","response.rejected","response.cancelled","response.incomplete","error"):
            h.server.answers["astra_pool"] = ["partial",{"type":event}]
            state = {"history":[],"effort":"max"}
            with self.assertRaises(proxy.ProxyError):
                chat.ask_lane("failed",state,"astra_pool",routing="strict")
            h.server.answers["astra_pool"] = ["done"]
            chat.ask_lane("new",state,"astra_pool",routing="strict")
            self.assertEqual([m["content"] for m in state["history"]], ["new","done"])
            self.assertEqual(len(h.server.calls[-1][1]["input"]),1)

    def test_scaffold(self):
        spec = {"steps":["Strip spaces",{"work":"Count characters","effort":"xhigh"}],
                "cases":[[" x ","x",1],["abc","abc",3]]}
        plan = dag.scaffold(spec)
        self.assertEqual(plan["tasks"][1]["effort"],"xhigh")
        self.assertEqual(plan["tasks"][1]["reads"],plan["tasks"][0]["writes"])
        self.assertEqual(len(plan["checks"]),2)
        with self.assertRaises(RuntimeError):
            dag.scaffold({**spec,"cases":[["foo","bar",3]]})
        for level in ef.LEVELS:
            self.assertEqual(dag.options("--effort "+level+" spec")[1],level)

    def test_runtime_resolution(self):
        with patch.object(runtime,"_cached",(0,None)), patch.object(runtime,"verified",side_effect=[False,True]):
            self.assertTrue(runtime.resolve().endswith(":8788"))
        with patch.object(runtime,"_cached",(0,None)), patch.object(runtime,"verified",return_value=True):
            self.assertEqual(runtime.resolve(),runtime.LEGACY)

    def test_committed_defaults(self):
        cfg = json.loads(Path(__file__).with_name("jinja_middleware.example.json").read_bytes())
        for k in ("preflight_routes","outbound_replace","inbound_replace","extra_codex_args"):
            self.assertEqual(cfg[k],[])
        self.assertEqual(cfg["response_retry"]["match_patterns"],[])


    def test_native_stdio_levels(self):
        import io
        events = [{"id":1},{"id":2,"result":{"thread":{"id":"w"}}},
                  {"id":3,"result":{"turn":{"id":"t"}}},
                  {"method":"item/completed","params":{"threadId":"w","item":{"type":"agentMessage","id":"i","text":"ok"}}},
                  {"method":"turn/completed","params":{"threadId":"w","turn":{"status":"completed"}}}]
        for level in ef.LEVELS:
            with self.subTest(level=level), patch.object(chat.jinja_stream.sp,"Popen") as popen:
                proc = popen.return_value
                proc.stdout = io.BytesIO("\n".join(map(json.dumps,events)).encode())
                proc.stderr = io.BytesIO()
                chat.jinja_stream.stream("chatgpt","gpt-6.3-astra","task",None,[],None,None,
                                         workspace=Path.cwd(),effort=level)
                args = popen.call_args.args[0]
                self.assertEqual(args[args.index("-Effort")+1],level)
                self.assertEqual(json.loads(proc.stdin.write.call_args.args[0])["params"]["effort"],level)
        ps = Path(dag.__file__).with_name("jinja_route.ps1").read_text()
        for flag in ("features.memories=false","memories.use_memories=false","memories.generate_memories=false",
                     "memories.dual_write=false","memories.disable_on_external_context=true"):
            self.assertGreaterEqual(ps.count(flag),2)

    def test_bad_preflight_and_conflicting_effort(self):
        with self.assertRaises(RuntimeError):
            chat.mw.check({"preflight_routes":[{"pattern":"["}]})
        with self.assertRaises(RuntimeError):
            ef.apply({"reasoning":{"effort":"low"}},"persistent")



    def test_refusal_is_visible_but_not_replayed(self):
        h = self.setup_session()
        h.server.answers["astra_pool"] = [{"type":"response.refusal.delta","delta":"declined"}]
        state = {"history":[]}
        self.assertEqual(chat.ask_lane("ask",state,"astra_pool",routing="strict")[0],"declined")
        self.assertEqual(state["history"],[])
