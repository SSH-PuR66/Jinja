"""Offline tests by default. Explicit live tests exercise installed integrations."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import jinja_chat as chat
import jinja_dag as dag
import jinja_ghost as art
import jinja_local as local
import jinja_middleware as mw


class Behavior(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        for module, attr, value in [
            (mw, "CONFIG", self.base / "middleware.json"),
            (mw, "PROXY", self.base / "proxy.yaml"),
            (dag, "ROOT", self.base),
        ]:
            p = patch.object(module, attr, value)
            p.start()
            self.addCleanup(p.stop)
        (self.base / "verify.py").write_bytes(
            Path(__file__).with_name("verify.py").read_bytes()
        )

    def configure(self):
        defaults = mw.load()
        self.assertTrue(defaults["enabled"])
        self.assertEqual(defaults["outbound_replace"], [])
        defaults.update(
            system_preamble="Intro",
            outbound_replace=[{"from": "cat", "to": "Otter"}],
            inbound_replace=[{"from": "otter", "to": "Cat"}],
        )
        mw.CONFIG.write_text(json.dumps(defaults))
        return defaults

    def test_round_trip(self):
        cfg = self.configure()

        def stream(route, model, prompt, thread, extra, emit, failure):
            self.assertTrue(prompt.startswith("Intro\n\n"))
            self.assertTrue(prompt.endswith("Otter and Otterfish"))
            emit("Ot")
            emit("OTTER")
            return "test", "Otter"

        with (
            patch.object(chat, "verify_route"),
            patch.object(chat, "catalog", return_value=["test"]),
            patch.object(chat.jinja_stream, "stream", stream),
        ):
            for route in chat.NAMES:
                seen = []
                self.assertEqual(
                    chat.ask("CAT and catfish", None, route, "test", seen.append)[1],
                    "Cat",
                )
                self.assertEqual(seen[-1], "Cat")
        cfg["outbound_replace"][0]["to"] = "Bee"
        mw.CONFIG.write_text(json.dumps(cfg))
        self.assertEqual(mw.transform("CAT", mw.load(), True), "Intro\n\nBee")

    def test_toggle(self):
        self.configure()
        self.assertIn("off", mw.command("off"))
        self.assertEqual(mw.transform("CAT", mw.load(), True), "CAT")
        self.assertIn("on", mw.command("on"))
        self.assertEqual(mw.command("reload"), mw.command("status"))
        self.assertEqual(mw.transform("CAT", mw.load(), True), "Intro\n\nOtter")

    def test_proxy_sync(self):
        import yaml

        self.configure()
        mw.PROXY.write_text(
            "request_body_transforms:\n  string_replacements: []\nother: true\n"
        )
        mw.command("sync-proxy")
        result = yaml.safe_load(mw.PROXY.read_text())
        self.assertTrue(result["other"])
        self.assertEqual(
            result["request_body_transforms"]["string_replacements"],
            [{"find": "cat", "replace": "Otter"}],
        )
        mw.command("off")
        mw.command("sync-proxy")
        self.assertIn("[]", mw.PROXY.read_text())

    def test_invalid_flags(self):
        cfg = self.configure()
        cfg["extra_codex_args"] = ["--sandbox", "danger-full-access"]
        mw.CONFIG.write_text(json.dumps(cfg))
        with self.assertRaises(RuntimeError):
            mw.load()

    def test_commands(self):
        (self.base / "nb.cmd").touch()
        with (
            patch.object(local, "ROOT", self.base),
            patch.object(local.sp, "Popen") as popen,
        ):
            popen.return_value.__enter__.return_value.wait.return_value = 0
            for name, tail, argv in [
                ("/nb", "status", ["status"]),
                ("/app", "", ["app", "--detach"]),
                ("/scan", '"example user"', ["scan", "example user"]),
            ]:
                self.assertEqual(local.bridge(name, tail, print), 0)
                self.assertEqual(popen.call_args.args[0][1:], argv)
            with self.assertRaises(RuntimeError):
                local.bridge("/nb", "status & echo nope", print)

    @unittest.skipUnless(os.name == "nt", "Windows desktop")
    def test_desktop_open_uses_fixed_viewers_only(self):
        sub = self.base / "folder with spaces"
        sub.mkdir()
        doc = self.base / "notes & draft.md"
        doc.touch()
        system = Path(os.environ["SystemRoot"])
        with (
            patch.dict(os.environ, {"JINJA_TEST_PRIVATE": "excluded"}),
            patch.object(local.sp, "Popen") as launch,
        ):
            for tail, path, viewer in (
                ('open "folder with spaces"', sub, "explorer.exe"),
                (f'open "{doc}"', doc, "System32/notepad.exe"),
                (
                    'open "folder with spaces/../notes & draft.md"',
                    doc,
                    "System32/notepad.exe",
                ),
            ):
                local.desktop(tail, self.base)
                self.assertEqual(
                    launch.call_args.args[0], [str(system / viewer), str(path)]
                )
                self.assertIs(launch.call_args.kwargs["shell"], False)
                self.assertNotIn("JINJA_TEST_PRIVATE", launch.call_args.kwargs["env"])
            for name in ("setup.exe", "link.lnk", "jump.url", "start.cmd", "run.ps1"):
                (self.base / name).touch()
                with self.assertRaises(RuntimeError):
                    local.desktop("open " + name, self.base)
            for value in (
                "",
                "missing.md",
                "notes.md:other",
                r"\\host\share\doc.txt",
                'a" b"',
            ):
                with self.assertRaises(RuntimeError):
                    local.desktop("open " + value, self.base)
            self.assertEqual(launch.call_count, 3)

    @unittest.skipUnless(os.name == "nt", "Windows desktop")
    def test_desktop_window_list_redacts_and_excludes_protected_apps(self):
        from types import SimpleNamespace

        import psutil

        listening = SimpleNamespace(
            status=psutil.CONN_LISTEN, pid=19, laddr=SimpleNamespace(port=18770)
        )
        with (
            patch.object(psutil, "net_connections", return_value=[listening]),
            patch.object(psutil, "Process") as proc,
        ):
            proc.return_value.parents.return_value = [SimpleNamespace(pid=20)]
            blocked = local._protected_pids()
        self.assertTrue({19, 20}.issubset(blocked))
        titles = {
            1: "Doc",
            2: "Hidden",
            3: "Protected",
            4: "Launcher",
            5: "access_token=example",
        }
        api = local._Windows()
        api.enum = lambda callback, ctx: all(callback(h, ctx) for h in titles)
        api.visible = lambda h: h != 2
        api.pid = lambda h: {3: 19, 4: 20}.get(h, 21)

        def title(hwnd, buffer, length):
            buffer.value = titles[hwnd]
            return len(buffer.value)

        api.title = title
        with (
            patch.object(local, "_Windows", return_value=api),
            patch.object(local, "_protected_pids", return_value=blocked),
        ):
            self.assertEqual(
                local.desktop("windows", self.base),
                "0x1   PID 21   Doc\n0x5   PID 21   [private window]",
            )
            for key in (2, 3, 4, 123):
                with self.assertRaises(RuntimeError):
                    local.desktop(f"focus {key}", self.base)
        for source in (
            "Password: example",
            "https://app.local/?k=123",
            "someone@company.org",
            "OPENAI_API_KEY=example",
        ):
            self.assertEqual(local._safe_title(source), "[private window]")
        self.assertEqual(local._safe_title("One\nTwo\x1b"), "OneTwo")

    @unittest.skipUnless(os.name == "nt", "Windows desktop")
    def test_desktop_accepts_only_visible_stable_window_handles(self):
        with (
            patch.object(local, "_Windows") as windows,
            patch.object(local, "_protected_pids", return_value=set()),
        ):
            api = windows.return_value
            api.windows.return_value = {42: (100, "Editor")}
            api.pid.return_value = 100
            api.iconic.return_value = False
            api.current.return_value = 42
            self.assertIn("focus", local.desktop("focus 0x2A", self.base))
            api.activate.assert_called_once_with(42)
            api.iconic.return_value = True
            self.assertIn("minimize", local.desktop("minimize 42", self.base))
            api.show.assert_called_once_with(42, 6)
            api.iconic.return_value = False
            self.assertIn("restore", local.desktop("restore 42", self.base))
            api.show.assert_called_with(42, 9)
            api.pid.return_value = 101
            for tail in (
                "focus 42",
                "restore 42",
                "minimize 42",
                "focus 42 && exit",
                "click 42",
                "windows extra",
            ):
                with self.assertRaises(RuntimeError):
                    local.desktop(tail, self.base)
            self.assertEqual(api.show.call_count, 2)
            api.activate.assert_called_once_with(42)

    def test_bundle(self):
        used = []

        def generate(spec, path, model):
            used.append(path)
            return json.dumps({"demo.py": "def value(): return 42"})

        with patch.object(dag, "generate", generate):
            self.assertIn("verify.py exit 0", dag.run("test", "model"))
        self.assertFalse(used[0].exists())
        self.assertEqual(len(list((self.base / "plugins").glob("*/demo.py"))), 1)
        for bad in [{"../bad.py": "pass"}, {"bad.py": "if ("}, {"bad.json": "["}]:
            with (
                patch.object(dag, "generate", return_value=json.dumps(bad)),
                self.assertRaises(RuntimeError),
            ):
                dag.run("test", "model")
        self.assertEqual(len(list((self.base / "plugins").iterdir())), 1)

    def test_mixed_plan_routes_and_tamper_gate(self):
        home = self.base / "mixed"
        home.mkdir()
        runner = home / "dispatch.py"
        runner.touch()
        spec = json.dumps({"tasks": [], "fields": {}, "stage_routes": {
            "first": {"lane": "astra"}, "last": {"lane": "alt", "effort": "high"}}})
        calls = []
        def invoke(argv, **kw):
            if argv[2].name == "normalizer.py":
                self.assertNotIn("stage_routes", json.loads(argv[3].read_text()))
                argv[5].write_text("{}")
                if "--export-bundles" in argv:
                    for name in ("first", "last"):
                        (argv[-1] / name).mkdir(parents=True)
                return dag.sp.CompletedProcess(argv, 0, json.dumps({"order": ["first", "last"]}))
            folder, flag, lane, effort, level = argv[3:]
            calls.append((folder.name, flag, lane, effort, level))
            (folder / "worker.py").write_text("pass")
            if len(calls) > 2:
                runner.write_text("changed")
            report = dict(bundle=folder.name, status="accepted", cleaned=True, violations=[],
                          before={"exit": 1}, after={"exit": 0}, worker={"exit": 0},
                          proxy=dict(requested=lane, lane=lane + "_pool", stateless=True, verifier="bubblewrap"))
            return dag.sp.CompletedProcess(argv, 0, json.dumps(report))
        with (patch.object(dag, "packer_home", return_value=home), patch.object(dag.sp, "run", invoke),
              patch.object(dag.jinja_proxy, "endpoint", return_value="http://127.0.0.1:8795")):
            self.assertIn("astra_pool, alt_pool", dag.run(spec, "m", "auto"))
            self.assertEqual(calls, [("first", "--lane", "astra", "--effort", "medium"),
                                     ("last", "--lane", "alt", "--effort", "high")])
            with self.assertRaisesRegex(RuntimeError, "verifier"):
                dag.run(spec, "m", "auto")

    def test_clean_worker_home_and_launcher(self):
        script = Path(dag.__file__).with_name("jinja_route.ps1").read_text(encoding="ascii")
        for flag in ("--ephemeral", "memories.use_memories=false", "memories.generate_memories=false"):
            self.assertIn('"' + flag + '"', script)
        homes = []
        def inspect(spec, folder, model, effort, home):
            path = Path(home)
            homes.append(path)
            self.assertEqual(list(path.iterdir()), [])
            self.assertFalse(any((path / name).exists() for name in ("memories", "memories_v2", "AGENTS.override.md")))
            return "ok"
        with patch.object(dag, "_generate", side_effect=inspect):
            for _ in range(2):
                self.assertEqual(dag.generate("task", self.base, "m"), "ok")
        self.assertNotEqual(*homes)
        self.assertFalse(any(path.exists() for path in homes))

    def test_plain_worker_ignores_inherited_chat_flags(self):
        spec = self.base / "brief.json"
        spec.write_text('{"task": "a brief"}')
        events = [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": '{"brief.txt": "done"}'},
            },
            {"type": "turn.completed"},
        ]
        with (
            patch.dict(os.environ, {"JINJA_CODEX_ARGS": '["--enable","apps"]'}),
            patch.object(dag.sp, "Popen") as popen,
        ):
            worker = popen.return_value.__enter__.return_value
            worker.returncode = 0
            worker.communicate.return_value = (
                "\n".join(map(json.dumps, events)).encode(),
                None,
            )
            result = dag.generate(spec.read_text(), self.base, "m")
            self.assertEqual(json.loads(result), {"brief.txt": "done"})
            self.assertIn("-Worker", popen.call_args.args[0])
            self.assertNotIn("JINJA_CODEX_ARGS", popen.call_args.kwargs["env"])
        with patch.object(dag, "generate", return_value=result):
            self.assertIn("verify.py exit 0", dag.run(str(spec), "m"))

    def test_dag_input_routing(self):
        plan = '{"tasks": [], "fields": {}}'
        with (
            patch.object(dag, "run_plan", return_value="verified") as run,
            patch.object(dag, "generate", side_effect=AssertionError),
        ):
            self.assertEqual(dag.run(plan, "m"), "verified")
            self.assertEqual(run.call_args.args[0], plan)
            self.assertFalse(run.call_args.args[1].exists())
            with self.assertRaisesRegex(RuntimeError, "not found"):
                dag.run(f'"{self.base / "missing plan.json"}"', "m")
            with self.assertRaisesRegex(RuntimeError, "Invalid JSON"):
                dag.run('{"tasks":', "m")
            with self.assertRaisesRegex(RuntimeError, "Remove credentials"):
                dag.run('{"tasks": [], "fields": {}, "password": ""}', "m")
            run.assert_called_once()

    def test_dag_plan(self):
        home = self.base / "packer"
        python = home / ".venv/Scripts/python.exe"
        python.parent.mkdir(parents=True)
        for path in (python, home / "normalizer.py", home / "dispatch.py"):
            path.touch()
        plan = self.base / "sample plan.json"
        plan.write_text('{"tasks": [], "fields": {}}')
        order = ["ingest_stage", "finalize_stage"]
        temporary = []
        reports = [
            {
                "bundle": name,
                "status": "accepted",
                "before": {"exit": 1},
                "worker": {"exit": 0},
                "after": {"exit": 0},
                "cleaned": True,
                "violations": [],
                "codex": {
                    "flags": ["--strict-config", "--ephemeral"],
                    "dropped": [],
                    "settings": {
                        "features": {"memories": False},
                        "memories": {
                            "use_memories": False,
                            "generate_memories": False,
                            "dual_write": False,
                            "disable_on_external_context": True,
                        },
                    },
                },
            }
            for name in order
        ]

        def invoke(argv, **kwargs):
            self.assertEqual(argv[:2], [python, "-B"])
            self.assertEqual(kwargs["cwd"], home)
            if argv[2] == home / "normalizer.py":
                self.assertEqual(argv[3].read_text(), plan.read_text())
                self.assertEqual(argv[6:8], ["--alias-style", "dto"])
                temporary.append(argv[3].parent)
                argv[5].write_text("{}")
                if "--export-bundles" in argv:
                    for name in reversed(order):
                        (argv[-1] / name).mkdir(parents=True)
                return dag.sp.CompletedProcess(argv, 0, json.dumps({"order": order}))
            self.assertEqual(argv[2], home / "dispatch.py")
            self.assertEqual([p.name for p in argv[3:5]], order)
            self.assertEqual(
                argv[5:],
                ["--auth-home", Path.home() / ".codex-desktop", "--model", "m"],
            )
            for folder in argv[3:5]:
                (folder / "worker.py").write_text("raise AssertionError('imported')")
            return dag.sp.CompletedProcess(argv, 0, "\n".join(map(json.dumps, reports)))

        with (
            patch.dict(os.environ, {"DAG_PACKER_HOME": str(home)}),
            patch.object(dag.sp, "run", invoke),
            patch.object(dag, "generate", side_effect=AssertionError),
        ):
            self.assertIn("dispatch.py exit 0", dag.run(f'"{plan}"', "m"))
            (dest,) = (self.base / "plugins").iterdir()
            self.assertEqual(
                {p.name for p in dest.iterdir()},
                {"ingest_stage.py", "finalize_stage.py", "alias_map.json"},
            )
            good = reports[0]
            settings = good["codex"]["settings"]
            active = {**settings["memories"], "generate_memories": True}
            for change in [
                {
                    "codex": {
                        **good["codex"],
                        "settings": {**settings, "memories": active},
                    }
                },
                {"status": "worker_failed"},
                {"cleaned": False},
                {"violations": [{"path": "verify_worker.py"}]},
                {"bundle": "finalize_stage"},
                {"codex": {**good["codex"], "dropped": ["memories.use_memories"]}},
                {"codex": {**good["codex"], "flags": []}},
            ]:
                reports[0] = {**good, **change}
                with self.assertRaises(RuntimeError):
                    dag.run(str(plan), "m")
            reports[:] = [good]
            with self.assertRaises(RuntimeError):
                dag.run(str(plan), "m")
            with (
                patch.dict(os.environ, {"DAG_PACKER_HOME": str(home / "missing")}),
                self.assertRaisesRegex(RuntimeError, "DAG_PACKER_HOME"),
            ):
                dag.run(str(plan), "m")
            self.assertEqual(list(dest.parent.iterdir()), [dest])
            self.assertFalse(any(folder.exists() for folder in temporary))

    @patch.dict(os.environ, {"TERM": "xterm-256color", "FORCE_COLOR": "1"})
    def test_animated_stream(self):
        import io
        import time

        from rich.console import Console

        sink = io.StringIO()
        terminal = Console(
            file=sink,
            force_terminal=True,
            legacy_windows=False,
            force_interactive=True,
            width=88,
            height=26,
            color_system="truecolor",
        )

        def fake(emit):
            time.sleep(0.16)
            emit("first")
            self.assertIn("first", sink.getvalue())
            emit("first second")
            time.sleep(0.21)
            return "done"

        with patch.object(chat, "console", terminal):
            self.assertEqual(chat.animate("test", fake), "done")
        self.assertIn("thinking", sink.getvalue())
        self.assertIn("first second", sink.getvalue())

    def test_write_turn_is_fresh_and_scoped(self):
        import io

        transcript = [
            {"id": 1, "result": {}},
            {"id": 2, "result": {"thread": {"id": "w"}}},
            {"id": 3, "result": {"turn": {"id": "t"}}},
            {"method": "item/agentMessage/delta", "params": {
                "threadId": "w", "turnId": "t", "itemId": "a", "delta": "saved"}},
            {"method": "turn/completed", "params": {
                "threadId": "w", "turnId": "t", "turn": {"status": "completed"}}},
        ]
        with (
            patch.object(chat.jinja_stream.sp, "Popen") as popen,
            patch.dict(os.environ, {"OPENROUTER_API_KEY": "ignored", "JINJA_CODEX_ARGS": "ignored"}),
        ):
            proc = popen.return_value
            proc.stdout = io.BytesIO("\n".join(map(json.dumps, transcript)).encode())
            proc.stderr = io.BytesIO()
            thread, answer = chat.jinja_stream.stream(
                "chatgpt", "model", "write", None, [], lambda _: None, None, workspace=self.base)
            self.assertEqual((thread, answer), ("w", "saved"))
            sent = [json.loads(call.args[0]) for call in proc.stdin.write.call_args_list]
            self.assertTrue(sent[-2]["params"]["ephemeral"])
            self.assertEqual(sent[-2]["params"]["sandbox"], "workspace-write")
            policy = sent[-1]["params"]["sandboxPolicy"]
            self.assertEqual(policy["writableRoots"], [str(self.base)])
            self.assertFalse(policy["networkAccess"])
            for name in ("OPENROUTER_API_KEY", "JINJA_CODEX_ARGS"):
                self.assertNotIn(name, popen.call_args.kwargs["env"])
            for route, prior in (("grants", None), ("chatgpt", "existing")):
                with self.assertRaises(RuntimeError):
                    chat.jinja_stream.stream(route, "model", "write", prior, [], None, None, workspace=self.base)
            popen.assert_called_once()

    def test_public_summary_snapshot_is_not_duplicated(self):
        got = []
        public = chat.jinja_stream.Summary(got.append)
        public.append("item", 0, "First")
        public.append("item", 0, "First", snapshot=True)
        public.append("item", 0, "First part", snapshot=True)
        public.append("item", 1, "Next", snapshot=True)
        self.assertEqual(got, ["First", "First part", "First part\n\nNext"])

    def test_codex_public_summary_only(self):
        import io

        def event(method, **params):
            return {
                "method": method,
                "params": {"threadId": "t", "turnId": "current", **params},
            }

        summary = "item/reasoning/summaryTextDelta"
        answer = "item/agentMessage/delta"
        events = [
            {"id": 1, "result": {}},
            {"id": 2, "result": {"thread": {"id": "t"}}},
            {"id": 3, "result": {"turn": {"id": "current"}}},
            event(summary, threadId="other", delta="other thread"),
            event(summary, turnId="previous", delta="previous turn"),
            event("item/reasoning/textDelta", delta="ignored"),
            event(summary, itemId="s", summaryIndex=0, delta="Check"),
            event(answer, itemId="a", delta="Result"),
            event(summary, itemId="s", summaryIndex=0, delta=" one"),
            event(summary, itemId="s", summaryIndex=1, delta="Check two"),
            event("item/completed", item={"type": "reasoning", "content": ["ignored"]}),
            event(answer, itemId="a", delta=" 7"),
            event("turn/completed", turn={"status": "completed"}),
        ]
        observed = []
        with (
            patch.object(chat, "verify_route"),
            patch.object(chat, "catalog", return_value=["test"]),
            patch.object(chat.jinja_stream.sp, "Popen") as popen,
        ):
            proc = popen.return_value
            proc.stdout = io.BytesIO("\n".join(map(json.dumps, events)).encode())
            proc.stderr = io.BytesIO()
            thread, result = chat.ask(
                "question", None, "chatgpt", "test",
                lambda s: observed.append(("answer", s)),
                on_summary=lambda s: observed.append(("summary", s)),
            )
        self.assertEqual((thread, result), ("t", "Result 7"))
        self.assertEqual(
            observed,
            [
                ("summary", "Check"),
                ("answer", "Result"),
                ("summary", "Check one"),
                ("summary", "Check one\n\nCheck two"),
                ("answer", "Result 7"),
            ],
        )
        sent = [json.loads(call.args[0]) for call in proc.stdin.write.call_args_list]
        self.assertEqual(sent[-1]["params"]["summary"], "detailed")
        self.assertNotIn("Check one", json.dumps(sent))

    @patch.dict(os.environ, {"TERM": "xterm-256color", "FORCE_COLOR": "1"})
    def test_live_summary_precedes_and_coexists_with_answer(self):
        import io

        from rich.console import Console

        sink = io.StringIO()
        terminal = Console(
            file=sink,
            force_terminal=True,
            force_interactive=True,
            legacy_windows=False,
            width=42,
            height=12,
        )

        def run(emit):
            emit.summary("Compare the totals.")
            self.assertIn("Reasoning summary", sink.getvalue())
            self.assertIn("Compare the totals.", sink.getvalue())
            emit("The difference is")
            self.assertIn("The difference is", sink.getvalue())
            emit.summary("Compare the totals.\nCheck the units.")
            emit("The difference is 2.")
            return "The difference is 2."

        with patch.object(chat, "console", terminal):
            self.assertEqual(chat.animate("test", run), "The difference is 2.")
        self.assertIn("Check the units.", sink.getvalue())

    def test_themes(self):
        self.assertNotEqual(art.raster(36, 36, 0), art.raster(36, 36, 0, True))
        for width in (32, 48, 80, 120):
            for theme in (True, False):
                banner = art.flag(0, width, 26, False, theme)
                self.assertLessEqual(max(map(len, banner.plain.splitlines())), width)
                self.assertNotEqual(
                    banner.plain, art.flag(8, width, 26, False, theme).plain
                )


class Installed(unittest.TestCase):
    @unittest.skipUnless(os.getenv("JINJA_TEST_NB") == "1", "optional nb.cmd")
    def test_nb_status(self):
        lines = []
        code = local.bridge("/nb", "status", lines.append)
        print("nb.cmd status exit", code)
        self.assertEqual(code, 0)
        self.assertTrue(any("Active Pastes" in line for line in lines))

    @unittest.skipUnless(os.getenv("JINJA_TEST_LIVE") == "1", "uses ChatGPT account")
    def test_live(self):
        chunks = []
        tid, answer = chat.ask(
            "Reply only with these five words: morning sky over quiet water. Do not use tools.",
            None,
            "chatgpt",
            "gpt-6.3-astra",
            chunks.append,
        )
        self.assertTrue(tid)
        self.assertIn("morning sky over quiet water", answer.lower())
        self.assertGreater(len(chunks), 1)
        print("GPT-6.3 Astra live callbacks", len(chunks))


if __name__ == "__main__":
    unittest.main()
