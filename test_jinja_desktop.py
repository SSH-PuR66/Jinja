"""The desktop contract uses only synthetic providers, folders and account data."""

import io
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import jinja_desktop as desktop


def local_status():
    return desktop.runtime.Status(desktop.runtime.LEGACY, "", {
        "middleware": {"enabled": True, "response_retry": False, "other": "hidden"},
        "lanes": {
            "astra_pool": [{"status": "ready", "model": "gpt-6.3-astra", "name": "hidden"}],
            "alt_pool": [{"status": "cooldown", "model": "company/sample:v2"},
                         {"status": "ready", "model": "alternate"}],
        },
        "header_policy_ok": True, "stateless": True, "no_downgrade": True, "worker_isolation": True,
        "config": "hidden",
    }, 8)


class OfflineForgeDemo(unittest.TestCase):
    def test_real_offline_cli_uses_a_private_temporary_journal_and_rolls_back(self):
        run = subprocess.run
        actions, folders, frames = [], set(), []

        def observe(args, **kwargs):
            self.assertEqual(args[0], sys.executable)
            self.assertEqual(Path(args[-2]), Path(desktop.forge.__file__).resolve())
            self.assertIn("-I", args)
            self.assertIn("-S", args)
            self.assertTrue(kwargs["check"])
            self.assertGreater(kwargs["timeout"], 0)
            self.assertLessEqual(kwargs["timeout"], 20)
            self.assertEqual(kwargs["creationflags"], getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.assertNotIn("TEST_PRIVATE_VALUE", kwargs["env"])
            root = Path(kwargs["env"]["LOCALAPPDATA"])
            self.assertNotEqual(root, app_data)
            self.assertEqual(root, Path(kwargs["env"]["TEMP"]))
            self.assertEqual(kwargs["cwd"].parent, root)
            actions.append(args[-1])
            folders.add(root)
            result = run(args, **kwargs)
            self.assertTrue(list((root / "JinjaForge").glob("*/journal.sqlite")))
            self.assertEqual((kwargs["cwd"] / "forge-result.json").exists(), args[-1] != "rollback")
            return result

        with tempfile.TemporaryDirectory() as existing:
            selected = Path(existing)
            app_data = selected / "user-data"
            app_data.mkdir()
            sentinel = selected / "forge-result.json"
            sentinel.write_bytes(b"original")
            with (patch.dict(os.environ, LOCALAPPDATA=str(app_data), TEST_PRIVATE_VALUE="hidden"),
                  patch.object(desktop.subprocess, "run", side_effect=observe)):
                desktop.Bridge(frames.append, selected).dispatch({"id": "sample", "action": "forge_demo"})
                self.assertEqual(os.environ["LOCALAPPDATA"], str(app_data))
            self.assertEqual(sentinel.read_bytes(), b"original")
            self.assertEqual(list(app_data.iterdir()), [])
        self.assertEqual(actions, ["demo", "verify", "rollback"])
        self.assertEqual(len(folders), 1)
        self.assertFalse(next(iter(folders)).exists())
        self.assertTrue(frames[0]["ok"])
        result = frames[0]["result"]
        self.assertGreater(result.pop("elapsed_ms"), 0)
        self.assertEqual(result, {"stages": 3, "verified": True, "rolled_back": True})


class DesktopContract(unittest.TestCase):
    def setUp(self):
        self.info = local_status()
        self.events = queue.Queue()
        self.bridge = desktop.Bridge(self.events.put, Path("sample"))
        self.local = self.enterContext(patch.object(desktop.runtime, "local_status", return_value=self.info))
        self.start = self.enterContext(patch.object(desktop.runtime, "ensure_primary", return_value=(self.info, True)))
        self.details = self.enterContext(patch.object(desktop.proxy, "health", side_effect=AssertionError))
        self.check = self.enterContext(patch.object(desktop.chat, "verify_route", return_value=None))
        self.native_chat = self.enterContext(patch.object(desktop.chat, "ask", side_effect=AssertionError))
        self.proxy_chat = self.enterContext(patch.object(desktop.chat, "ask_lane", side_effect=AssertionError))
        self.enterContext(patch.object(desktop, "installed", return_value=False))
        self.enterContext(patch.object(desktop.subprocess, "Popen", side_effect=AssertionError))

    def request(self, action, **params):
        self.bridge.dispatch({"id": "test", "action": action, **params})
        return self.events.get(timeout=2)

    def test_passive_status_reports_only_public_shape(self):
        reply = self.request("status")
        self.assertTrue(reply["ok"])
        result = reply["result"]
        self.assertNotIn("hidden", json.dumps(reply))
        self.assertEqual(result["endpoint"], "127.0.0.1:8787")
        self.assertEqual(result["latency_ms"], 8)
        self.assertEqual(result["lanes"]["alt"][0], {"model": "company/sample:v2", "status": "cooldown"})
        self.assertEqual(result["accounts"], {"chatgpt": True, "grants": True})
        self.assertEqual(result["middleware"], {"enabled": True, "response_retry": False})
        for flag in ("online", "stateless", "no_downgrade", "worker_isolation", "policy_ok"):
            self.assertTrue(result[flag])
        self.local.assert_called_once_with(desktop.runtime.LEGACY)
        self.start.assert_not_called()
        self.details.assert_not_called()
        self.native_chat.assert_not_called()
        self.proxy_chat.assert_not_called()

    def test_explicit_start_and_no_leaked_startup_errors(self):
        self.assertTrue(self.request("start")["result"]["started"])
        self.start.assert_called_once_with()
        self.start.side_effect = RuntimeError("hidden")
        reply = self.request("start")
        self.assertFalse(reply["ok"])
        self.assertNotIn("hidden", str(reply))

    def test_readiness_is_separate_from_account_configuration(self):
        self.check.side_effect = [None, RuntimeError("hidden")]
        self.local.return_value = desktop.runtime.Status(desktop.runtime.LEGACY, "Proxy unavailable")
        result = self.request("status")["result"]
        self.assertFalse(result["online"])
        self.assertFalse(result["proxy_available"])
        self.assertEqual(result["accounts"], {"chatgpt": True, "grants": False})
        self.assertEqual(result["lanes"], {"astra": [], "alt": []})
        self.assertNotIn("hidden", str(result))

    def test_timing_requires_explicit_refresh_and_matching_route(self):
        self.details.side_effect = None
        row = {"model": "company/sample:v2", "status": "cooldown",
               "cooldown_seconds": 3600, "cooldown_until": "2026-12-26T12:00:00Z"}
        self.details.return_value = {"lanes": {"alt_pool": [{**row, "reason": "hidden"}]}}
        self.assertEqual(self.request("routes")["result"]["lanes"]["alt"][0], row)
        self.details.return_value["lanes"]["alt_pool"][0]["model"] = "reordered"
        self.assertNotIn("cooldown_until", self.request("routes")["result"]["lanes"]["alt"][0])
        self.info.rows("astra_pool")[0]["status"] = "unchecked"
        self.details.reset_mock()
        self.assertTrue(self.request("routes")["ok"])
        self.details.assert_not_called()

    def test_model_and_account_details_are_sanitized(self):
        self.info.rows("alt_pool")[0]["model"] = "https://hidden.invalid"
        self.info.rows("alt_pool")[1]["model"] = "sk-" + "hidden" * 3
        self.assertNotIn("hidden", str(self.request("status")))

    def test_doctor_only_returns_check_results(self):
        with patch.object(desktop.forge, "command", return_value=json.dumps({
            "powershell": True, "codex": False, "wsl": True, "dag": True, "diagnostic": "hidden",
            "packages": {"rich": True, "yaml": False, "prompt_toolkit": True, "token": "hidden"},
        })) as doctor:
            reply = self.request("doctor")["result"]
            self.assertTrue(reply["powershell"] and reply["proxy"] and reply["dag"])
            self.assertFalse(reply["codex"])
            self.assertNotIn("hidden", json.dumps(reply))
            self.assertEqual(reply["python"], sys.version.split()[0])
            doctor.assert_called_once_with(Path("sample"), "doctor")

    def test_demo_rejects_parameters_and_suppresses_subprocess_diagnostics(self):
        with patch.object(desktop.subprocess, "run", side_effect=subprocess.TimeoutExpired("hidden", 20)) as runner:
            for extra in ({"path": "hidden"}, {"command": "other"}, {"engine": "native"}):
                self.assertFalse(self.request("forge_demo", **extra)["ok"])
            runner.assert_not_called()
            reply = self.request("forge_demo")
            self.assertFalse(reply["ok"])
            self.assertIn("timed out", reply["error"])
            self.assertNotIn("hidden", str(reply))
            self.assertFalse(runner.call_args.kwargs["cwd"].exists())
        self.details.assert_not_called()
        self.start.assert_not_called()
        self.native_chat.assert_not_called()
        self.proxy_chat.assert_not_called()

    def test_demonstration_rejects_a_false_rollback_receipt(self):
        def child(args, **kwargs):
            output = kwargs["cwd"] / "forge-result.json"
            output.write_bytes(b"still present")
            phase = "rolled_back" if args[-1] == "rollback" else "verified"
            receipt = {"phase": phase, "engine": "offline", "stages": 3}
            return subprocess.CompletedProcess(args, 0, json.dumps(receipt).encode())

        with patch.object(desktop.subprocess, "run", side_effect=child) as runner:
            self.assertFalse(self.request("forge_demo")["ok"])
            self.assertEqual(runner.call_count, 3)
            self.assertFalse(runner.call_args.kwargs["cwd"].exists())

    def test_only_picker_controls_terminal_working_directory(self):
        chosen = Path("sample") / "a folder & project"
        with (patch.object(desktop, "choose_workspace", side_effect=[None, chosen]),
              patch.object(desktop, "open_terminal") as open_terminal):
            result = self.request("workspace", path="other")["result"]
            self.assertTrue(result["canceled"])
            self.assertEqual(result["workspace"], "sample")
            self.assertFalse(self.request("workspace")["result"]["canceled"])
            self.assertTrue(self.request("terminal", command="other")["ok"])
            open_terminal.assert_called_once_with(chosen)

    def test_grants_and_proxy_require_primary_direct_chat_does_not(self):
        self.local.return_value = desktop.runtime.Status(desktop.runtime.LEGACY, "Offline")
        for lane in ("astra", "alt", "grants"):
            self.assertFalse(self.request("chat", lane=lane, text="test")["ok"])
        self.native_chat.assert_not_called()
        self.proxy_chat.assert_not_called()
        self.native_chat.side_effect = [("thread", "reply")]
        self.assertEqual(self.request("chat", lane="chatgpt", text="test")["result"]["text"], "reply")
        self.start.assert_not_called()

    def test_account_configuration_failure_prevents_direct_call(self):
        self.check.side_effect = RuntimeError("hidden")
        for lane in ("chatgpt", "grants"):
            reply = self.request("chat", lane=lane, text="test")
            self.assertFalse(reply["ok"])
            self.assertNotIn("hidden", str(reply))
        self.native_chat.assert_not_called()

    def test_direct_threads_are_independent_and_failed_resume_is_discarded(self):
        self.native_chat.side_effect = [
            ("a", "reply"), ("b", "other"), RuntimeError("hidden"), ("new", "fresh"), ("b", "resumed"),
        ]
        for lane in ("chatgpt", "grants", "chatgpt", "chatgpt", "grants"):
            reply = self.request("chat", lane=lane, text="message", effort="high")
            self.assertNotIn("hidden", str(reply))
        calls = self.native_chat.call_args_list
        self.assertEqual([c.args[1] for c in calls], [None, None, "a", None, "b"])
        self.assertTrue(all(c.kwargs["effort"] == "high" for c in calls))
        self.assertEqual(self.bridge.sessions["chatgpt"].turns, 2)
        self.assertEqual(self.bridge.sessions["grants"].turns, 2)
        self.assertEqual(self.request("clear", lane="grants")["result"]["turns"], 0)
        self.assertEqual(self.bridge.sessions["chatgpt"].turns, 2)

    def test_strict_stream_history_and_sanitization(self):
        calls = []
        marker = "sk-" + "hidden"

        def reply(prompt, state, lane, emit, *, routing):
            calls.append((lane, len(state["history"]), state["effort"], routing))
            emit("Partial " + marker)
            state["history"].append({"content": prompt})
            return 'Done\n{"password":"hidden"}', {"lane": lane, "model": "sample"}

        self.proxy_chat.side_effect = reply
        for lane in ("astra", "alt", "astra"):
            event = self.request("chat", lane=lane, text="test", effort="low")
            self.assertEqual(event["event"], "delta")
            self.assertNotIn("hidden", str(event))
            done = self.events.get(timeout=2)
            self.assertTrue(done["ok"])
            self.assertNotIn("hidden", str(done))
            self.assertEqual(done["result"]["served_lane"], lane)
        self.assertEqual(calls, [
            ("astra_pool", 0, "low", "strict"), ("alt_pool", 0, "low", "strict"),
            ("astra_pool", 1, "low", "strict"),
        ])

    def test_stopped_late_response_does_not_overwrite_new_turn(self):
        blocked, release, finished = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def reply(prompt, state, lane, emit, **kwargs):
            state["history"].append({"content": prompt})
            if prompt == "old":
                blocked.set()
                release.wait(3)
                try:
                    emit("stale")
                finally:
                    finished.set()
            return "accepted", {"lane": lane}

        self.proxy_chat.side_effect = reply
        self.bridge.dispatch({"id": "old", "action": "chat", "lane": "alt", "text": "old"})
        self.assertTrue(blocked.wait(2))
        self.assertFalse(self.request("chat", lane="alt", text="second")["ok"])
        stopped = self.request("stop", lane="alt")
        self.assertEqual(stopped, {"id": "old", "ok": False, "error": "Response stopped."})
        self.assertTrue(self.events.get(timeout=2)["result"]["stopped"])
        self.assertTrue(self.request("chat", lane="alt", text="new")["ok"])
        release.set()
        self.assertTrue(finished.wait(2))
        self.assertEqual(self.bridge.sessions["alt"].history, [{"content": "new"}])
        self.assertTrue(self.events.empty())

    def test_invalid_input_and_unavailable_routes_never_send(self):
        self.info.rows("astra_pool")[0]["status"] = "cooldown"
        for fields in ({"lane": "astra", "text": "test"}, {"lane": "auto", "text": "test"},
                       {"lane": "alt", "text": " "}, {"lane": "alt", "text": "test", "effort": "invalid"},
                       {"lane": "alt", "text": "x" * (desktop.MAX_TEXT + 1)}):
            self.assertFalse(self.request("chat", **fields)["ok"])
        self.assertFalse(self.request("execute", command="hidden")["ok"])
        self.proxy_chat.assert_not_called()
        self.native_chat.assert_not_called()

    def test_malformed_actions_and_ids_are_not_dispatched(self):
        with (patch.object(desktop, "open_terminal") as terminal,
              patch.object(desktop, "choose_workspace") as picker):
            for value in (None, 0, False, ["start"], {"action": "chat"}, "terminal\nother", "/work", "hidden"):
                result = self.request(value, command="hidden")
                self.assertFalse(result["ok"])
                self.assertNotIn("hidden", str(result))
            for ident in ("", None, True, ["abc"], {}, "a\nb", "x" * 97, "sk-" + "unused"):
                self.bridge.dispatch({"id": ident, "action": "start"})
                result = self.events.get(timeout=2)
                self.assertEqual(result["id"], "")
                self.assertFalse(result["ok"])
            terminal.assert_not_called()
            picker.assert_not_called()
        self.local.assert_not_called()
        self.start.assert_not_called()
        self.native_chat.assert_not_called()
        self.proxy_chat.assert_not_called()

    def test_canceled_silent_providers_cannot_exhaust_thread_pool(self):
        entered = queue.Queue()
        release = threading.Event()
        self.addCleanup(release.set)

        def delayed(*args, **kwargs):
            entered.put(True)
            release.wait(5)
            return "late", {"lane": "astra_pool"}

        self.proxy_chat.side_effect = delayed
        for index in range(len(desktop.LANES)):
            self.bridge.dispatch({"id": str(index), "action": "chat", "lane": "astra", "text": "test"})
            self.assertTrue(entered.get(timeout=2))
            self.assertFalse(self.request("stop", lane="astra")["ok"])
            self.assertTrue(self.events.get(timeout=2)["result"]["stopped"])
        blocked = self.request("chat", lane="astra", text="overflow")
        self.assertFalse(blocked["ok"])
        self.assertIn("still closing", blocked["error"])
        self.assertEqual(self.proxy_chat.call_count, len(desktop.LANES))
        release.set()
        for _ in desktop.LANES:
            self.assertTrue(self.bridge.slots.acquire(timeout=2))
        for _ in desktop.LANES:
            self.bridge.slots.release()
        self.assertTrue(self.events.empty())
        self.assertTrue(self.request("chat", lane="astra", text="next")["ok"])
        self.assertEqual(self.bridge.sessions["astra"].turns, 1)

    def test_redirected_request_exposes_serving_lane_without_mixing_conversations(self):
        def redirected(prompt, state, lane, emit, **kwargs):
            state["history"].append({"content": prompt})
            return "alternate answer", {"lane": "alt_pool", "model": "sample"}

        self.proxy_chat.side_effect = redirected
        result = self.request("chat", lane="astra", text="test")["result"]
        self.assertEqual((result["lane"], result["served_lane"]), ("astra", "alt"))
        self.assertEqual(self.bridge.sessions["astra"].history, [])
        self.assertEqual(self.bridge.sessions["alt"].history, [])

    def test_history_budget_rejects_extra_message_without_trimming_context(self):
        history = [{"content": "prior"}]
        self.bridge.sessions["alt"].history = history
        with patch.object(desktop, "MAX_HISTORY", 6):
            reply = self.request("chat", lane="alt", text="hi")
        self.assertFalse(reply["ok"])
        self.assertIn("Conversation full", reply["error"])
        self.assertEqual(self.bridge.sessions["alt"].history, history)
        self.proxy_chat.assert_not_called()

    def test_oversized_answer_and_failed_turn_are_not_committed(self):
        def bad_turn(prompt, state, lane, emit, **kwargs):
            state["history"].append({"content": prompt})
            return "x" * (desktop.MAX_ANSWER + 1), {"lane": lane}

        self.proxy_chat.side_effect = bad_turn
        self.assertFalse(self.request("chat", lane="alt", text="test")["ok"])
        self.assertEqual(self.bridge.sessions["alt"].history, [])
        self.assertEqual(self.bridge.sessions["alt"].turns, 0)

    def test_bad_frames_do_not_desynchronize_json_lines(self):
        source = io.BytesIO(b"hidden\n[]\n" + b"x" * (desktop.MAX_FRAME + 1) + b"\n"
                            + b'{"id":"next","action":"status"}\n')
        sink = io.BytesIO()
        desktop.run(source, sink)
        self.assertNotIn(b"hidden", sink.getvalue())
        replies = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual([x["ok"] for x in replies], [False, False, False, True])
        self.assertEqual(replies[-1]["id"], "next")


if __name__ == "__main__":
    unittest.main()
