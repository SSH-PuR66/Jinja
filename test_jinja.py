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
