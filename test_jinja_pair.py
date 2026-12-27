"""Command-line and terminal behavior of the combined launcher, entirely offline."""
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rich.console import Console

import jinja_chat as chat
import jinja_proxy as proxy
import jinja_runtime as runtime
from test_jinja_runtime import summary


class CombinedLauncher(unittest.TestCase):
    def setUp(self):
        self.out = io.StringIO()
        self.enterContext(patch.object(chat, "console", Console(file=self.out, width=100, color_system=None)))
        self.info = runtime.Status("http://127.0.0.1:8789", "", summary(), 7)
        self.probe = self.enterContext(patch.object(proxy, "status", return_value=self.info))
        self.up = self.enterContext(patch.object(runtime, "ensure_primary"))
        self.read_health = proxy.health
        self.enterContext(patch.object(chat, "intro"))
        self.enterContext(patch.object(chat.sys, "stdin", io.StringIO()))
        for module, name in ((proxy, "stream"), (proxy, "health"), (runtime, "resolve"), (chat, "ask")):
            self.enterContext(patch.object(module, name, side_effect=AssertionError("unexpected request")))

    def test_status_has_no_startup_or_provider_request(self):
        self.assertEqual(chat.cli(["status"]), 0)
        self.up.assert_not_called()
        screen = self.out.getvalue()
        for expected in ("127.0.0.1:8789", "Astra 1/1 ready", "Alt 0/1 ready", "1 unchecked", "7 ms local"):
            self.assertIn(expected, screen)
        self.assertNotIn("sample-model", screen)

    def test_cli_json_summary_is_machine_readable_and_private(self):
        with patch("sys.stdout", new_callable=io.StringIO) as stream:
            self.assertEqual(chat.cli(["status", "--json"]), 0)
        info = json.loads(stream.getvalue())
        self.assertEqual(info["lanes"]["astra_pool"], {"ready": 1, "total": 1})
        self.assertEqual(info["endpoint"], self.info.url)
        self.assertNotIn("sample-model", stream.getvalue())
        self.up.assert_not_called()

    def test_desktop_launcher_inherits_the_current_project(self):
        with (patch.object(chat.os, "startfile", create=True) as launch,
              patch.object(Path, "is_file", return_value=True)):
            self.assertEqual(chat.cli(["desktop"]), 0)
            launch.assert_called_once_with(str(chat.ROOT / "bin" / "Jinja.exe"), cwd=str(Path.cwd()))
        self.up.assert_not_called()
        self.probe.assert_not_called()

    def test_bundled_proxy_respects_explicit_installations(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            repo = root / "sse-dev-proxy"
            repo.mkdir()
            (repo / "pyproject.toml").touch()
            with (patch.object(runtime, "__file__", str(root / "jinja_runtime.py")),
                  patch.dict(os.environ, SSE_PROXY_HOME="")):
                self.assertEqual(runtime.proxy_home(), repo)
                external = root / "external"
                with patch.dict(os.environ, SSE_PROXY_HOME=str(external)):
                    self.assertEqual(runtime.proxy_home(), external)
                (root / "jinja.local.json").write_text(json.dumps({"SSE_PROXY_HOME": str(external)}))
                self.assertEqual(runtime.proxy_home(), external)

    def test_bundled_proxy_uses_the_parent_middleware_file(self):
        repo = chat.ROOT / "sse-dev-proxy"
        with (patch.object(runtime, "proxy_home", return_value=repo),
              patch.object(Path, "is_file", return_value=True),
              patch.object(runtime, "_listeners", side_effect=[set(), {8795}]),
              patch.object(runtime, "local_status", return_value=self.info),
              patch.object(runtime.subprocess, "Popen") as launch,
              patch.object(runtime.time, "sleep"), patch.dict(os.environ, {}, clear=True)):
            runtime._start(8795)
            self.assertEqual(launch.call_args.kwargs["env"]["JINJA_MIDDLEWARE_PATH"],
                             str(chat.ROOT / "jinja_middleware.json"))

    def test_offline_status_and_invalid_arguments(self):
        self.probe.return_value = runtime.Status(runtime.LEGACY, "Offline")
        self.assertEqual(chat.cli(["status"]), 1)
        self.assertIn("jinja up", self.out.getvalue())
        self.assertEqual(chat.cli(["up", "unexpected-input"]), 2)
        self.assertNotIn("unexpected-input", self.out.getvalue())
        self.up.assert_not_called()

    def test_up_enters_chat_only_after_success(self):
        primary = runtime.Status(runtime.LEGACY, "", summary(), 2)
        with patch.object(chat, "main") as main:
            self.up.side_effect = RuntimeError("Port already occupied")
            self.assertEqual(chat.cli(["up"]), 1)
            main.assert_not_called()
            self.up.side_effect = None
            self.up.return_value = (primary, True)
            self.assertEqual(chat.cli(["up"]), 0)
            main.assert_called_once_with(primary, started=True)
            self.probe.assert_not_called()

    def test_paired_session_never_moves_to_a_sidecar(self):
        primary = runtime.Status(runtime.LEGACY, "", summary(), 2)
        self.up.return_value = (primary, False)
        self.probe.side_effect = [primary, runtime.Status(runtime.LEGACY, "Proxy unavailable")]
        with proxy.paired_session():
            self.assertEqual(proxy.endpoint(), runtime.LEGACY)
            with self.assertRaisesRegex(proxy.ProxyError, "8787"):
                proxy.endpoint()
        self.assertFalse(proxy._paired)

    def test_failed_local_status_never_refreshes_credentials_to_get_tab_label(self):
        with patch.object(proxy, "BASE", "http://127.0.0.1:8795"):
            for problem in ("Local authentication required", "Invalid proxy status", "Unrecognized service"):
                self.assertIsNone(proxy.active_alt(runtime.Status(proxy.BASE, problem)))

    def test_show_local_wait_time_without_echoing_invalid_data(self):
        self.assertEqual(proxy.cooldown_label({"cooldown_seconds": 90}), " 90s")
        self.assertEqual(proxy.cooldown_label({"cooldown_seconds": 0}), "")
        self.assertEqual(proxy.cooldown_label({"cooldown_seconds": 150, "cooldown_until": "bad"}), " 3m")
        label = proxy.cooldown_label({"cooldown_seconds": 7201, "cooldown_until": "2026-12-26T22:32:42Z"})
        self.assertIn("2h 01m", label)
        self.assertIn(":42 local", label)

    def test_overview_and_real_endpoint_on_each_tab(self):
        with patch("builtins.input", side_effect=[
            "/status", "/alt", "/status", "/proxy", "/chatgpt", "/status", "/grants", "/status", "/exit",
        ]):
            self.assertEqual(chat.cli([]), 0)
        screen = self.out.getvalue()
        self.assertIn("127.0.0.1:8789/lanes/astra_pool", screen)
        self.assertIn("127.0.0.1:8789/lanes/alt_pool", screen)
        self.assertNotIn("8787/lanes/", screen)
        self.assertIn("ChatGPT Direct", screen)
        self.assertIn("org_proxy  ·  http://127.0.0.1:8787/v1", screen)
        self.up.assert_not_called()

    def test_display_only_commands_do_not_keep_probing(self):
        with patch("builtins.input", side_effect=["/help", "/new", "/clear", "/flag", "/exit"]):
            self.assertEqual(chat.cli([]), 0)
        self.probe.assert_called_once()

    def test_connection_error_reports_the_connected_port(self):
        with patch.object(proxy, "connect") as connect:
            conn = connect.return_value
            conn.host, conn.port = "127.0.0.1", 8789
            conn.request.side_effect = ConnectionRefusedError
            with self.assertRaisesRegex(proxy.ProxyError, r"127\.0\.0\.1:8789"):
                self.read_health()
            conn.host = "private.invalid"
            with self.assertRaises(proxy.ProxyError) as caught:
                self.read_health()
            self.assertNotIn("private", str(caught.exception))
