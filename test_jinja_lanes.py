"""Lane tabs and commands against a stub proxy. Offline; never touches the real registry."""

import io
import json
import re
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from rich.console import Console

import jinja_chat as chat
import jinja_dag as dag
import jinja_middleware as mw
import jinja_proxy as proxy
from test_jinja_runtime import summary


def row(name, status="ready", **kw):
    return {"name": name, "type": "codex_profile", "model": "gpt-6.3-astra", "status": status, "reason": None, "cooldown_seconds": 0,
            "last_error": None, "tokens_today": 12, "daily_token_cap": None, "spend_guard": "ChatGPT sign-in only", **kw}


class Stub(BaseHTTPRequestHandler):
    def log_message(self, *args): ...

    def do_GET(self):
        if self.path == "/lanes/local/status":
            lanes = {lane: [{"model": r["model"], "status": r["status"]} for r in rows]
                     for lane, rows in self.server.health["lanes"].items()}
            return self.reply(200, summary(lanes=lanes, middleware=self.server.health["middleware"]))
        self.reply(200, self.server.health)

    def reply(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self):
        lane = self.path.split("/")[2]
        self.server.routing = self.headers.get("x-proxy-routing")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((lane, body))
        answer = self.server.answers[lane]
        if isinstance(answer, dict):
            return self.reply(429, {"error": answer})
        self.send_response(200)
        self.send_header("x-proxy-lane", lane)
        self.send_header("x-proxy-route", "r1")
        self.end_headers()
        try:
            for delta in answer:
                if delta is None:
                    return
                event = delta if isinstance(delta, dict) else {"type": "response.output_text.delta", "delta": delta}
                self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
                self.wfile.flush()
                if delta == "HANG":
                    self.server.gone = self.connection.recv(1) == b""
                    return
            self.wfile.write(b'data: {"type": "response.completed", "response": {}}\n\n')
        except OSError:
            self.server.gone = True


class Lanes(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        self.server.calls, self.server.gone = [], False
        self.server.answers = {"astra_pool": ["Hi ", "there"], "alt_pool": ["alt ", "here"]}
        self.server.health = {
            "lanes": {"astra_pool": [row("acct_01", "cooldown", reason="usage limit", cooldown_seconds=90)],
                      "alt_pool": [row("mine", model="my-model")]},
            "middleware": {"enabled": True, "response_retry": False},
        }
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.sink = io.StringIO()
        (self.base / "verify.py").write_bytes(Path(__file__).with_name("verify.py").read_bytes())
        for module, attr, value in [
            (proxy, "BASE", f"http://127.0.0.1:{self.server.server_port}"),
            (proxy, "ROUTES", self.base / "proxy_routes.json"),
            (proxy, "POOL", self.base / "pool"),
            (mw, "CONFIG", self.base / "middleware.json"),
            (dag, "ROOT", self.base),
            (chat, "console", Console(file=self.sink, width=200, color_system=None)),
        ]:
            p = patch.object(module, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def session(self, *lines):
        """Run the real main loop over typed lines; returns (screen, prompts shown)."""
        prompts = []
        feed = iter([*lines, "/exit"])

        def typed(prompt):
            prompts.append(prompt)
            return next(feed)

        with patch("builtins.input", typed), patch.object(chat.sys.stdin, "isatty", lambda: False, create=True):
            chat.main()
        return self.sink.getvalue(), prompts

    def test_auto_is_opt_in_with_independent_history(self):
        output, _ = self.session("one", "/auto", "two", "/astra", "three")
        self.assertIn("Auto (Astra", output)
        self.assertEqual([[m["content"] for m in b["input"]] for _, b in self.server.calls],
                         [["one"], ["two"], ["one", "Hi there", "three"]])

    def test_tools_follow_the_user_across_tabs_and_directories(self):
        source = self.base / "first"
        dest = self.base / "second"
        source.mkdir()
        dest.mkdir()
        path = dest / "report.txt"
        output, _ = self.session(
            "/cd " + str(source), "/write hello.txt test", "/apply",
            "/alt", "save this", f'/save "{path}"', "/apply", "/chatgpt",
            "/read hello.txt", "/auto", "/plugins", "/desktop help", "/undo"
        )
        self.assertIn("test", output)
        self.assertIn("/desktop windows", output)
        self.assertIn("/edit", output)
        self.assertEqual((source / "hello.txt").read_bytes(), b"test")
        self.assertFalse(path.exists())
        self.assertEqual(len(self.server.calls), 1)

    def test_project_switch_changes_relative_dag_but_keeps_tabs_separate(self):
        project = self.base / "next project"
        project.mkdir()
        plan = '{"tasks": [], "fields": {}}'
        (project / "plan.json").write_text(plan)
        with (
            patch.object(dag.Toolkit, "_known_projects", return_value=[project]),
            patch.object(dag, "run_plan", return_value="verified") as run,
        ):
            output, _ = self.session("/projects", "/cd @2", "/alt", "/status", "/dag --lane auto plan.json")
        self.assertIn(str(project), output)
        self.assertEqual(run.call_args.args[0], plan)
        self.assertEqual(run.call_args.args[-1], "auto")
        self.assertEqual(self.server.calls, [])

    def test_edit_stages_only_with_no_chat_context(self):
        path = self.base / "two words.txt"
        path.write_bytes(b"one\r\n")
        self.server.answers["astra_pool"] = ["[rerouted -> alt_pool]\n", json.dumps({"text": "two\n"})]
        output, _ = self.session("/auto", f'/edit "{path}" update', "/diff")
        self.assertIn("+two", output)
        self.assertEqual(path.read_bytes(), b"one\r\n")
        self.assertEqual(self.server.routing, "auto")
        self.assertEqual(len(self.server.calls[0][1]["input"]), 1)
        self.assertNotIn(str(path.parent), self.server.calls[0][1]["input"][0]["content"])
        self.session(f'/edit "{path}" update', "/apply")
        self.assertEqual(path.read_bytes(), b"two\r\n")

    def test_proxy_plan_requires_matching_worker_evidence(self):
        good = {"bundle":"stage", "status":"accepted", "before":{"exit":1},
                "worker":{"exit":0}, "after":{"exit":0}, "cleaned":True, "violations":[],
                "proxy":{"requested":"auto", "stateless":True, "verifier":"bubblewrap", "lane":"alt_pool"}}
        self.assertTrue(dag.accepted(good, "stage", "auto"))
        self.assertFalse(dag.accepted(good, "stage", "astra"))
        for change in [{"verifier":"host"}, {"stateless":False},{"lane":"other"}]:
            self.assertFalse(dag.accepted({**good, "proxy":{**good["proxy"],**change}}, "stage", "auto"))

    def test_three_tabs_with_separate_histories(self):
        _, prompts = self.session("one", "two", "/switch", "three", "/switch", "/switch", "/new", "four")
        self.assertEqual([p.split(" > ")[0] for p in prompts[:1] + prompts[2:3] + prompts[4:6]],
                         ["Astra Pool (gpt-6.3-astra)", "Astra Pool (gpt-6.3-astra)", "Alt Endpoint · my-model", "ChatGPT Direct · gpt-6.3-astra"])
        sent = [(lane, [m["content"] for m in body["input"]]) for lane, body in self.server.calls]
        self.assertEqual(sent, [("astra_pool", ["one"]), ("astra_pool", ["one", "Hi there", "two"]),
                                ("alt_pool", ["three"]), ("astra_pool", ["four"])])

    def test_tab_key_keeps_each_draft(self):
        from prompt_toolkit.application import create_app_session
        from prompt_toolkit.input import create_pipe_input
        from prompt_toolkit.output import DummyOutput

        shown = []
        original = chat.PromptSession.prompt

        def prompt(session, message, default=""):
            shown.append((re.sub(r"<[^>]+>", "", message.value).strip(" ❯"), default))
            return original(session, message, default=default)

        with create_pipe_input() as keys, create_app_session(input=keys, output=DummyOutput()):
            keys.send_text("draft a\tdraft b\t\t\x1b[Z\t\x15/exit\r")
            with patch.object(chat.PromptSession, "prompt", prompt), patch.object(chat.sys, "stdin") as i, patch.object(chat.sys, "stdout") as o:
                i.isatty.return_value = o.isatty.return_value = True
                chat.main()
        astra, alt, direct = "Astra Pool (gpt-6.3-astra)", "Alt Endpoint · my-model", "ChatGPT Direct · gpt-6.3-astra"
        self.assertEqual(shown, [(astra, ""), (alt, ""), (direct, ""), (astra, "draft a"), (direct, ""), (astra, "draft a")])

    def test_routes_and_mw_commands(self):
        screen, _ = self.session("/routes", "/mw status", "/mw retry on", "/mw retry off", "/mw off", "/mw on", "/mw reload", "/mw what")
        self.assertRegex(screen, r"○ acct_01 .* cooldown 90s")
        self.assertIn("usage limit", screen)
        self.assertRegex(screen, r"● mine .* my-model")
        self.assertIn("retry on, 0 patterns", screen)
        self.assertIn("Middleware off", screen)
        self.assertIn("/mw status | on", screen)
        self.assertFalse(mw.load()["response_retry"]["enabled"])

    def test_old_middleware_files_still_load(self):
        old = {"enabled": True, "system_preamble": "P", "outbound_replace": [{"from": "", "to": ""}, {"from": "c(a)t", "to": r"\1", "regex": True}],
               "inbound_replace": [], "extra_codex_args": []}
        mw.CONFIG.write_text(json.dumps(old))
        self.assertEqual(mw.transform("CAT", mw.load(), True), "P\n\nA")
        mw.CONFIG.write_text(json.dumps({**old, "context_suffix": "S", "case_insensitive": False}))
        self.assertEqual(mw.transform("CAT cat", mw.load(), True), "P\n\nCAT a\n\nS")
        for bad in ({"typo": 1}, {"outbound_replace": [{"from": "(", "to": "", "regex": True}]}, {"response_retry": {"enabled": 1}}):
            mw.CONFIG.write_text(json.dumps({**old, **bad}))
            with self.assertRaises(RuntimeError):
                mw.load()

    def test_exhausted_pool_is_explained_and_not_added_to_history(self):
        self.server.answers["astra_pool"] = {"message": "Every gpt-6.3-astra entry is unavailable", "code": "astra_pool_exhausted"}
        screen, _ = self.session("one", "two")
        self.assertIn("Every gpt-6.3-astra entry is unavailable", screen)
        self.assertEqual(len(self.server.calls[1][1]["input"]), 1)

    def test_reroute_marker_is_shown_but_not_sent_back(self):
        self.server.answers["astra_pool"] = ["[rerouted -> alt_pool]\n\n", "from alt"]
        screen, _ = self.session("one", "two")
        self.assertIn("[rerouted -> alt_pool]", screen)
        self.assertEqual(self.server.calls[1][1]["input"][1]["content"], "from alt")

    def test_lane_public_summary_never_enters_history(self):
        summary = {"type": "response.reasoning_summary_text.delta", "item_id": "s"}
        self.server.answers["astra_pool"] = [
            {"type": "response.reasoning_text.delta", "delta": "ignored"},
            {**summary, "delta": "Check "},
            "answer ",
            {**summary, "delta": "A"},
            {**summary, "summary_index": 1, "delta": "password=omitted"},
            "only",
        ]
        answers, summaries = [], []
        state = {"history": []}
        answer, _ = chat.ask_lane("test", state, "astra_pool", answers.append, on_summary=summaries.append)
        self.assertEqual(answer, "answer only")
        self.assertEqual(answers, ["answer ", "answer only"])
        self.assertEqual(summaries, ["Check ", "Check A", "Check A\n\n[redacted]"])
        self.assertEqual(self.server.calls[-1][1]["reasoning"], {"summary": "detailed"})
        self.assertIsNone(self.server.routing)
        chat.ask_lane("next", state, "alt_pool", on_summary=summaries.append)
        sent = self.server.calls[-1][1]
        self.assertNotIn("reasoning", sent)
        self.assertEqual([m["content"] for m in sent["input"]], ["test", "answer only", "next"])

    def test_reset_replaces_partial_answer_summary_and_route(self):
        summary = {"type": "response.reasoning_summary_text.delta", "item_id": "s"}
        self.server.answers["astra_pool"] = [
            {**summary, "delta": "first summary"},
            "partial",
            {"type": "proxy.stream_reset", "lane": "alt_pool", "route": "second"},
            {**summary, "delta": "second summary"},
            "complete",
        ]
        state = {"history": []}
        answers, summaries = [], []
        answer, info = chat.ask_lane(
            "question", state, "astra_pool", answers.append, on_summary=summaries.append, routing="auto"
        )
        self.assertEqual(self.server.routing, "auto")
        self.assertNotIn("reasoning", self.server.calls[-1][1])
        self.assertEqual(answers, ["partial", "", "complete"])
        self.assertEqual(summaries, ["first summary", "", "second summary"])
        self.assertEqual(answer, "complete")
        self.assertEqual(info, {"lane": "alt_pool", "route": "second", "note": ""})
        self.assertEqual([m["content"] for m in state["history"]], ["question", "complete"])

    def test_incomplete_and_invalid_reset_never_commit(self):
        reset = {"type": "proxy.stream_reset", "lane": "alt_pool", "route": "backup"}
        refusal = {"type": "response.refusal.delta", "delta": "unavailable"}
        for mode, events in [
            (None, ["partial", None]),
            ("auto", ["partial", {"type": "response.incomplete"}]),
            ("auto", ["partial", {"type": "response.completed", "response": {"status": "incomplete"}}]),
            ("auto", [refusal, reset, "a different answer"]),
            ("strict", ["partial", reset, "a different answer"]),
        ]:
            self.server.answers["astra_pool"] = events
            state = {"history": []}
            with self.assertRaises(proxy.ProxyError):
                chat.ask_lane("test", state, "astra_pool", routing=mode)
            self.assertEqual(self.server.routing, mode)
            self.assertEqual(state["history"], [])
        self.server.answers["astra_pool"] = [refusal]
        self.assertEqual(chat.ask_lane("test", state, "astra_pool", routing="auto")[0], "unavailable")

    def test_interrupt_closes_the_connection(self):
        self.server.answers["astra_pool"] = ["HANG"]

        def emit(_):
            raise KeyboardInterrupt

        with self.assertRaises(KeyboardInterrupt):
            proxy.stream("astra_pool", [], emit)
        deadline = time.monotonic() + 5
        while not self.server.gone and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(self.server.gone)

    def test_alt_set_saves_activates_and_rolls_back(self):
        screen, _ = self.session("/alt set a https://a.test/v1 m1 KEY-ONE", "/alt set b https://b.test/v1 m2 env:B_KEY responses", "/alt set nope")
        self.assertIn("live now", screen)
        self.assertNotIn("KEY-ONE", screen)
        saved = json.loads(proxy.ROUTES.read_text())
        self.assertEqual([(e["name"], e["wire_api"]) for e in saved["alt_pool"]], [("b", "responses"), ("a", "chat_completions")])
        self.server.health["error"] = "proxy_routes.json is invalid: alt_pool.0.base_url"
        with self.assertRaisesRegex(RuntimeError, "Not saved"):
            proxy.alt_set("c http://bad.test m k")
        self.assertEqual(json.loads(proxy.ROUTES.read_text()), saved)
        self.assertEqual([p.name for p in self.base.glob("proxy_routes.json.*")], [])
        history = chat.History()
        history.append_string("/alt set a https://a.test m KEY")
        history.append_string("hello")
        self.assertEqual(list(history.get_strings()), ["hello"])

    def test_pool_add_codex(self):
        def login(home):
            (home / "auth.json").write_text("{}")
            return 0

        for _ in range(2):  # signing in again must not add a second entry
            self.assertIn("signed in", proxy.add_codex("acct_01", login))
        self.assertEqual(json.loads(proxy.ROUTES.read_text())["astra_pool"],
                         [{"type": "codex_profile", "name": "acct_01", "codex_home": str(self.base / "pool" / "acct_01")}])
        with self.assertRaises(RuntimeError):
            proxy.add_codex("acct_02", lambda home: 1)
        with self.assertRaises(RuntimeError):
            proxy.add_codex("..\\evil", login)
        self.assertEqual(len(json.loads(proxy.ROUTES.read_text())["astra_pool"]), 1)

    def test_dag_lanes(self):
        bundle = json.dumps({"demo.py": "x = 1"})
        self.server.answers["alt_pool"] = ["```json\n", bundle, "\n```"]
        self.assertIn("via alt_pool/r1 · verify.py exit 0", dag.run("make it", "m", "alt"))
        self.server.answers["astra_pool"] = {"message": "all out", "code": "astra_pool_exhausted"}
        self.assertIn("via alt_pool/r1", dag.run("make it", "m", "auto"))
        with self.assertRaisesRegex(RuntimeError, "all out"):
            dag.run("make it", "m", "astra")
        self.server.answers["astra_pool"] = {"message": "bad request", "code": "other"}
        with self.assertRaisesRegex(RuntimeError, "bad request"):  # auto is for exhaustion only
            dag.run("make it", "m", "auto")
        self.assertEqual(dag.split_lane("--lane alt write\nit"), ("alt", "write\nit"))
        self.assertEqual(dag.split_lane("write --lane docs"), (None, "write --lane docs"))
        with self.assertRaises(RuntimeError):
            dag.split_lane("--lane gpu x")
        screen, _ = self.session("/dag --lane alt build it")
        self.assertIn("via alt_pool/r1", screen)

    def test_alias_commands(self):
        screen, _ = self.session(
            '/mw alias add "Project Falcon" Widget --both', "/mw alias add CamelCase other", r"/mw alias add v(\d+)\.x version-\1 --regex"
        )
        self.assertIn("Alias Project Falcon → Widget and back", screen)
        cfg = mw.load()
        self.assertEqual([p["from"] for p in cfg["outbound_replace"]], ["Project Falcon", "CamelCase", r"v(\d+)\.x"])
        self.assertEqual(mw.transform("project falcon v3.x", cfg, True), "Widget version-3")
        self.assertEqual(mw.transform("the widget", cfg, False), "the Project Falcon")
        mw.command('alias add "Project Falcon" Gadget')  # same word again replaces the rule
        self.assertEqual(len(mw.load()["outbound_replace"]), 3)
        mw.command("alias add a b --both")
        self.session("/mw alias rm a", "/mw alias rm CamelCase")
        cfg = mw.load()
        self.assertEqual([p["from"] for p in cfg["outbound_replace"]], [r"v(\d+)\.x", "Project Falcon"])
        self.assertNotIn({"from": "b", "to": "a", "regex": False}, cfg["inbound_replace"])
        before = mw.CONFIG.read_bytes()
        for bad in ("alias rm nothing", "alias add x( y --regex", "alias add a b --regex --both", 'alias add "a b', "alias add x* y --regex"):
            with self.assertRaises(RuntimeError):
                mw.command(bad)
        self.assertEqual(mw.CONFIG.read_bytes(), before)
        self.assertIn("/mw alias add", mw.command("alias add onlyone"))

    def test_pattern_commands(self):
        screen, _ = self.session(r"/mw pattern add \ANope\b  [A-Z]", "/mw pattern list", "/mw pattern rm 1", "/mw pattern list")
        self.assertIn(r"1  \ANope\b  [A-Z]", screen)  # kept exactly, capitals and spaces included
        self.assertIn("No patterns.", screen)
        with self.assertRaises(RuntimeError):
            mw.command("pattern add (")
        self.assertEqual(mw.load()["response_retry"]["match_patterns"], [])

    @unittest.skipUnless(proxy.PRESETS.is_file(), "optional companion route catalog")
    def test_cloud_operations(self):
        screen, _ = self.session("/alt preset list", "/alt add custom https://first.test/v1 first",
                                 "/alt add xfield https://second.test/v1 second env:SECOND responses",
                                 "/alt reorder xfield,custom")
        self.assertIn("oathbreaker", screen)
        self.assertEqual([e["name"] for e in proxy.load_routes()["alt_pool"]], ["xfield", "custom"])
        self.session("/alt remove custom")
        self.assertEqual(proxy.load_routes()["alt_pool"][0]["api_key_env"], "SECOND")
        self.assertEqual(len(proxy.load_routes()["alt_pool"]), 1)
        self.assertEqual(dag.options("--effort high --lane alt spec"), ("alt", "high", "spec"))

    @unittest.skipUnless(proxy.PRESETS.is_file(), "optional companion route catalog")
    def test_presets(self):
        with patch.object(proxy, "has_env", lambda name: name == "OPENROUTER_API_KEY"):
            screen, _ = self.session(
                "/discover", "/alt preset glm-free env:OPENROUTER_API_KEY", "/alt preset nvidia-kimi env:NVIDIA_API_KEY",
                "/pool preset felo env:MY_FELO", "/pool preset openai env:OPENAI_API_KEY", "/pool preset azure env:AZ --paid",
                "/pool preset azure env:AZ resource=my-res --paid", "/pool preset codex-students", "/alt preset glm-free sk-or-realkey",
            )
        self.assertRegex(screen, r"nvidia-kimi\s+moonshotai/kimi-k3.1-pro\s+free")
        self.assertIn("/alt preset glm-free env:OPENROUTER_API_KEY   (key found)", screen)
        self.assertIn("setx NVIDIA_API_KEY", screen)
        self.assertIn("openai costs money", screen)
        self.assertIn("resource=<resource>", screen)
        self.assertIn("developers.openai.com/codex/community/students", screen)
        self.assertIn("Keys go in as env:NAME only", screen)
        saved = json.loads(proxy.ROUTES.read_text())
        self.assertEqual([(e["name"], e["api_key"], e["allow_paid"]) for e in saved["alt_pool"]],
                         [("nvidia-kimi", "env:NVIDIA_API_KEY", False), ("glm-free", "env:OPENROUTER_API_KEY", False)])
        self.assertEqual([(e["name"], e["allow_paid"], e["daily_token_cap"]) for e in saved["astra_pool"]],
                         [("felo", False, 200000), ("azure", True, 250000)])

    def test_configured_middleware_loads_without_opening_a_live_profile(self):
        fixture = Path(mw.__file__).with_name("jinja_middleware.example.json")
        data = json.loads(fixture.read_text(encoding="utf8"))
        data.update(system_preamble="Example", context_suffix="Example context")
        data["response_retry"]["match_patterns"] = [f"sample-{i}" for i in range(5)]
        mw.CONFIG.write_text(json.dumps(data), encoding="utf8")
        cfg = mw.load()
        self.assertEqual(cfg["system_preamble"], "Example")
        self.assertEqual(cfg["context_suffix"], "Example context")
        self.assertEqual(cfg["response_retry"]["match_patterns"], data["response_retry"]["match_patterns"])


class ToolkitFiles(unittest.TestCase):
    def test_project_picker_is_local_stable_and_revalidates(self):
        project = self.base / "project"
        project.mkdir()
        with patch.object(dag.Toolkit, "_known_projects", return_value=[
            self.base, self.base / ".ssh", project, self.base / "missing", project
        ]):
            with self.assertRaises(RuntimeError):
                self.run_local("/cd", "@1")
            self.assertEqual(self.run_local("/projects").splitlines(),
                             [f"@1  {self.base}  (current)", f"@2  {project}"])
            self.assertEqual(self.run_local("/cd", "@2"), str(project))
            self.assertEqual(self.run_local("/cd", "-"), str(self.base))
            project.rmdir()
            with self.assertRaises(RuntimeError):
                self.run_local("/cd", "@2")
            self.assertEqual(self.run_local("/pwd"), str(self.base))

    def test_restricted_launch_folder_does_not_trap_navigation(self):
        with patch.object(Path, "cwd", return_value=self.base / "Windows"):
            tools = dag.Toolkit()
            self.assertEqual(tools.run("/cd", str(self.base)), str(self.base))
            with self.assertRaises(RuntimeError):
                dag.Toolkit(self.base / "Windows")

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.base = Path(root.name)
        self.tools = dag.Toolkit(self.base)
        self.run_local = self.tools.run

    def test_navigation_and_literal_text(self):
        target = self.base / "my files"
        target.mkdir()
        other = dag.Toolkit(target)
        self.assertEqual(self.run_local("/pwd"), str(self.base))
        self.assertEqual(self.run_local("/cd", '"my files"'), str(target))
        self.assertEqual(self.tools.cwd, target)
        self.assertEqual(self.run_local("/cd", ".."), str(self.base))
        self.assertEqual(other.cwd, target)
        self.assertIsNone(self.run_local("/unknown"))
        self.assertIn("my files", self.run_local("/ls"))
        path = target / "my note.txt"
        text = "  One\n" + r"C:\some folder\here & %temp% > |" + "   "
        preview = self.run_local("/write", f'"{path}" {text}')
        self.assertIn("+  One", preview)
        self.assertEqual(self.run_local("/diff"), preview)
        self.assertFalse(path.exists())
        with self.assertRaises(RuntimeError):
            self.run_local("/write", "other.txt ignored")
        self.run_local("/apply")
        self.assertEqual(other.run("/read", "my note.txt"), text)
        self.assertEqual(self.run_local("/find", "*.TXT"), str(path.relative_to(self.base)))
        self.assertIn("my note.txt", self.run_local("/ls", str(target)))
        self.run_local("/undo")
        self.assertFalse(path.exists())
        self.assertEqual(list(target.iterdir()), [])

    def test_append_discard_save_and_undo(self):
        path = self.base / "note.md"
        original = b"\xef\xbb\xbfhi\r\n"
        path.write_bytes(original)
        self.assertIn("+new", self.run_local("/append", "note.md new"))
        self.assertEqual(path.read_bytes(), original)
        self.run_local("/apply")
        self.assertEqual(path.read_bytes(), original + b"new")
        self.run_local("/undo")
        self.assertEqual(path.read_bytes(), original)
        with self.assertRaises(RuntimeError):
            self.run_local("/save", "note.md", "")
        self.run_local("/save", "note.md", "first")
        self.run_local("/discard")
        self.assertEqual(path.read_bytes(), original)
        self.run_local("/save", "note.md", "last")
        self.run_local("/apply")
        self.assertEqual(path.read_text(encoding="utf-8-sig"), "last")

    def test_external_changes_block_edit_apply_undo(self):
        path = self.base / "code.py"
        path.write_bytes(b"original\n")
        source, old = self.tools.edit_source("code.py")
        self.assertEqual((source, old), (str(path), "original\n"))
        path.write_bytes(b"new\n")
        with self.assertRaisesRegex(RuntimeError, "source changed"):
            self.tools.stage_edit(source, old, "replacement\n")
        diff = self.tools.stage_edit(source, "new\n", "replacement\n")
        self.assertIn("-new\n+replacement", diff)
        path.write_bytes(b"concurrent\n")
        with self.assertRaisesRegex(RuntimeError, "changed externally"):
            self.run_local("/apply")
        self.assertEqual(path.read_bytes(), b"concurrent\n")
        self.run_local("/discard")
        self.run_local("/write", "code.py latest")
        self.run_local("/apply")
        path.write_bytes(b"after apply")
        with self.assertRaisesRegex(RuntimeError, "changed externally"):
            self.run_local("/undo")
        self.assertEqual(path.read_bytes(), b"after apply")

    def test_protected_files_and_plain_text_guards(self):
        for name in (".env.local", "proxy_routes.json", "auth.json", ".git/config",
                     "jinja_middleware.json", "Windows/file", ".ssh/key", "file.txt:stream"):
            with self.subTest(name=name), self.assertRaises(RuntimeError):
                self.run_local("/write", f'"{name}" blocked')
        for value in (b"\0binary", b"bad\xff", b"password=placeholder", b"a" * 128001):
            (self.base / "ordinary.txt").write_bytes(value)
            with self.assertRaises(RuntimeError):
                self.tools.edit_source("ordinary.txt")
        with self.assertRaises(RuntimeError):
            self.run_local("/write", "note.txt password=placeholder")
        self.assertEqual(self.run_local("/diff"), "No pending changes.")

    def test_hardlinks_and_reparse_entries(self):
        import stat
        from types import SimpleNamespace

        file = self.base / "a.txt"
        file.write_text("untouched")
        (self.base / "b.txt").hardlink_to(file)
        with self.assertRaises(RuntimeError):
            self.run_local("/write", "a.txt changed")
        fake = SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with patch.object(Path, "lstat", return_value=fake), self.assertRaises(RuntimeError):
            self.run_local("/read", "junction/note.txt")
        self.assertEqual(file.read_text(), "untouched")

    def test_failed_replace_leaves_no_temp_files(self):
        path = self.base / "target.txt"
        path.write_text("unchanged")
        self.run_local("/write", "target.txt pending")
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(RuntimeError):
            self.run_local("/apply")
        self.assertEqual(path.read_text(), "unchanged")
        self.assertEqual(list(self.base.iterdir()), [path])
        self.run_local("/apply")
        self.assertEqual(path.read_text(), "pending")

    def test_plugin_listing_never_executes_generated_files(self):
        plugin = self.base / "plugins" / "dag_sample"
        plugin.mkdir(parents=True)
        (plugin / "__init__.py").write_text("raise AssertionError")
        with patch.object(dag, "ROOT", self.base):
            listing = self.run_local("/plugins")
        self.assertIn("/write", listing)
        self.assertIn("dag_sample", listing)
        self.assertEqual([p.name for p in plugin.iterdir()], ["__init__.py"])


if __name__ == "__main__":
    unittest.main()
