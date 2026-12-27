"""Offline integration tests for Jinja's loopback discovery and explicit startup."""

import io
import json
import socket
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import jinja_runtime as runtime


PRIVATE = "synthetic-private-value"
PRIMARY = "http://127.0.0.1:8787"
PROTECTED = (18765, 18766, 18768, 18770, 18779, 62192)


def summary(**changes):
    return {
        "service": "sse-dev-proxy",
        "header_policy_ok": True,
        "build_id": runtime.BUILD,
        "model": "gpt-6.3-astra",
        "stateless": True,
        "no_downgrade": True,
        "worker_isolation": True,
        "capabilities": ["effort", "preflight", "clean_worker", "reservations_v1", "multi_route_v1"],
        "routing_modes": ["strict", "auto"],
        "middleware": {"enabled": True, "response_retry": False},
        "lanes": {
            "astra_pool": [{"model": "gpt-6.3-astra", "status": "ready"}],
            "alt_pool": [{"model": "sample-model", "status": "unchecked"}],
        },
        **changes,
    }


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.env = {"JINJA_PROXY_TOKEN": PRIVATE}
        self.enterContext(patch.object(runtime, "os", SimpleNamespace(getenv=self.env.get)))
        self.enterContext(patch.object(runtime, "_cached", (0, None)))
        self.enterContext(patch.object(runtime, "proxy_home", return_value=Path("synthetic-proxy")))
        self.files = self.enterContext(patch.object(Path, "is_file", return_value=True))
        self.listeners = []
        self.inspection = self.enterContext(patch.object(
            runtime.psutil, "net_connections", return_value=self.listeners,
        ))
        self.now = 100.0
        self.enterContext(patch.object(runtime, "time", SimpleNamespace(
            monotonic=lambda: self.now, sleep=self.advance,
        )))
        self.process = self.enterContext(patch.object(runtime.subprocess, "Popen"))
        self.process.return_value.poll.return_value = None
        self.replies = {}
        self.connections = []
        self.http = self.enterContext(patch.object(
            runtime.http.client, "HTTPConnection", side_effect=self.connect,
        ))

    def advance(self, seconds):
        self.now += seconds

    def listen(self, port, *, ip="127.0.0.1", code=200, body=None):
        self.listeners.append(SimpleNamespace(
            status=runtime.psutil.CONN_LISTEN, family=socket.AF_INET6 if ":" in ip else socket.AF_INET,
            laddr=SimpleNamespace(ip=ip, port=port), pid=123,
        ))
        self.replies[port] = (code, summary() if body is None else body)

    def connect(self, host, port, timeout):
        self.assertIn(host, ("127.0.0.1", "localhost", "::1"))
        self.assertNotIn(port, PROTECTED)
        conn = Mock()
        self.connections.append(conn)
        if port not in self.replies:
            conn.request.side_effect = ConnectionRefusedError(PRIVATE)
            return conn
        code, body = self.replies[port]
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        conn.getresponse.return_value = SimpleNamespace(status=code, read=io.BytesIO(raw).read)
        return conn

    def simulate_start(self, expected_port):
        def start(args, **kwargs):
            self.assertIn("--jinja", args)
            self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
            self.assertEqual(args[args.index("--port") + 1], str(expected_port))
            self.assertNotIn(PRIVATE, repr(args))
            self.listen(expected_port)
            return self.process.return_value

        self.process.side_effect = start

    def test_status_only_reads_local_summary_without_credentials(self):
        self.listen(8787)
        status = runtime.local_status(PRIMARY)
        self.assertTrue(status.ok)
        self.assertEqual(status.rows("astra_pool")[0]["status"], "ready")
        self.assertEqual(status.rows("alt_pool")[0]["status"], "unchecked")
        self.assertGreaterEqual(status.latency_ms, 0)
        conn, = self.connections
        conn.request.assert_called_once()
        self.assertEqual(conn.request.call_args.args[:2], ("GET", "/lanes/local/status"))
        self.assertNotIn(PRIVATE, repr(conn.request.call_args))
        conn.close.assert_called_once()
        self.process.assert_not_called()

    def test_unsafe_or_protected_status_urls_never_connect(self):
        for url in (
            "http://example.invalid:8787", "https://127.0.0.1:8787", "http://127.0.0.1",
            "http://127.0.0.1:99999", f"http://{PRIVATE}@127.0.0.1:8787",
            f"{PRIMARY}/v1/{PRIVATE}", f"{PRIMARY}?q={PRIVATE}", f"{PRIMARY}#{PRIVATE}",
            *(f"http://{host}:{port}" for host in ("127.0.0.1", "[::1]") for port in PROTECTED),
        ):
            with self.subTest(url=url):
                state = runtime.local_status(url, headers={"Authorization": PRIVATE})
                self.assertFalse(state.ok)
                self.assertNotIn(PRIVATE, repr(state))
        self.http.assert_not_called()

    def test_no_redirects_auth_retry_or_echoed_failures(self):
        for code in (301, 307, 401, 403, 500):
            with self.subTest(code=code):
                self.replies[8787] = (code, {"error": PRIVATE})
                count = len(self.connections)
                status = runtime.local_status(PRIMARY)
                self.assertFalse(status.ok)
                if code == 401:
                    self.assertIn("auth", status.problem.lower())
                self.assertNotIn(PRIVATE, repr(status))
                self.assertEqual(len(self.connections), count + 1)
                self.connections[-1].request.assert_called_once()
                self.connections[-1].close.assert_called_once()

    def test_invalid_summary_is_not_available_for_routing(self):
        for body in (
            b"{", b"x" * 65537, [], summary(service=PRIVATE), summary(header_policy_ok=False),
            summary(header_policy_ok=1), summary(build_id="old"), summary(model="other"),
            summary(stateless=False), summary(no_downgrade=False), summary(worker_isolation=False),
            summary(capabilities=["effort"]), summary(routing_modes=["auto"]),
            summary(error=PRIVATE), summary(middleware={"error": PRIVATE}), summary(middleware=None),
            summary(lanes=None), summary(lanes={"astra_pool": []}),
            summary(lanes={"astra_pool": [{"model": "x", "status": PRIVATE}], "alt_pool": []}),
            summary(lanes={"astra_pool": [], "alt_pool": [{"model": 3, "status": "ready"}]}),
        ):
            with self.subTest(body_type=type(body).__name__):
                self.replies[8787] = (200, body)
                status = runtime.local_status(PRIMARY)
                self.assertFalse(status.ok)
                self.assertEqual(status.rows("astra_pool"), [])
                self.assertIsNone(status.data)
                self.assertNotIn(PRIVATE, repr(status))

    def test_offline_current_and_verified_never_start_a_proxy(self):
        self.assertFalse(runtime.current().ok)
        self.assertFalse(runtime.verified(8787))
        self.http.assert_not_called()
        self.process.assert_not_called()

    def test_protected_listeners_are_never_probed(self):
        for port in PROTECTED:
            self.listen(port, ip="::")
            self.assertFalse(runtime.verified(port))
        self.assertFalse(runtime.current().ok)
        self.http.assert_not_called()
        self.process.assert_not_called()

    def test_recheck_cached_port_when_service_changes_or_disappears(self):
        self.listen(8787)
        self.listen(8788)
        self.listen(8789)
        self.assertEqual(runtime.resolve(), PRIMARY)
        self.replies[8787] = (200, summary(service="other"))
        self.assertEqual(runtime.current().url, "http://127.0.0.1:8788")
        self.assertEqual(runtime.resolve(), "http://127.0.0.1:8788")
        self.listeners[:] = [row for row in self.listeners if row.laddr.port != 8788]
        del self.replies[8788]
        self.assertEqual(runtime.current().url, "http://127.0.0.1:8789")
        self.assertEqual(runtime.resolve(), "http://127.0.0.1:8789")
        self.process.assert_not_called()

    def test_first_compatible_running_proxy_is_reused(self):
        self.listen(8787, body=summary(service="other"))
        self.listen(8789)
        self.listen(8790)
        self.assertFalse(runtime.verified(8787))
        self.assertTrue(runtime.verified(8789))
        self.assertEqual(runtime.current().url, "http://127.0.0.1:8789")
        self.assertEqual(runtime.resolve(), "http://127.0.0.1:8789")
        self.process.assert_not_called()

    def test_live_primary_wins_and_explicit_up_is_idempotent(self):
        self.listen(8788)
        self.listen(8787)
        self.assertEqual(runtime.resolve(), PRIMARY)
        status, started = runtime.ensure_primary()
        self.assertEqual(status.url, PRIMARY)
        self.assertFalse(started)
        self.process.assert_not_called()

    def test_resolve_can_start_only_a_sidecar_and_reuses_it(self):
        self.simulate_start(8788)
        self.assertEqual(runtime.resolve(), "http://127.0.0.1:8788")
        self.assertTrue(runtime.current().ok)
        self.advance(60)
        self.assertEqual(runtime.resolve(), "http://127.0.0.1:8788")
        self.process.assert_called_once()

    def test_resolve_skips_occupied_ports_in_both_families(self):
        self.listen(8787, ip="::1", code=401)
        self.listen(8788, ip="0.0.0.0", code=404)
        self.listen(8789, ip="::", body=summary(service="other"))
        self.simulate_start(8790)
        self.assertEqual(runtime.resolve(), "http://127.0.0.1:8790")
        self.process.assert_called_once()

    def test_custom_sidecar_cannot_target_a_protected_or_invalid_port(self):
        for port in (*PROTECTED, 8787, 0, 80, 65536, "malformed"):
            with self.subTest(port=port):
                self.env["JINJA_SIDECAR_PORT"] = str(port)
                with self.assertRaises(RuntimeError):
                    runtime.resolve()
        self.http.assert_not_called()
        self.process.assert_not_called()

    def test_custom_sidecar_refuses_occupied_port_without_substitution(self):
        self.env["JINJA_SIDECAR_PORT"] = "12000"
        self.listen(12000, ip="::", code=403)
        with self.assertRaises(RuntimeError):
            runtime.resolve()
        self.process.assert_not_called()

    def test_explicit_start_promotes_primary_without_disturbing_sidecar(self):
        self.listen(8788)
        self.assertEqual(runtime.resolve(), "http://127.0.0.1:8788")
        self.simulate_start(8787)
        status, started = runtime.ensure_primary()
        self.assertTrue(started)
        self.assertTrue(status.ok)
        self.assertEqual(runtime.resolve(), PRIMARY)
        self.assertEqual(runtime.current().url, PRIMARY)
        self.assertFalse(runtime.ensure_primary()[1])
        self.process.assert_called_once()

    def test_explicit_start_never_replaces_an_incompatible_or_locked_primary(self):
        self.listen(8788)
        self.listen(8787, ip="::")
        for reply in ((401, PRIVATE), (200, summary(service=PRIVATE)), (200, summary(header_policy_ok=False))):
            self.replies[8787] = reply
            with self.assertRaises(RuntimeError) as err:
                runtime.ensure_primary()
            self.assertNotIn(PRIVATE, str(err.exception))
        self.process.assert_not_called()

    def test_explicit_start_respects_a_configured_alternative_url(self):
        self.env["JINJA_PROXY_URL"] = "http://127.0.0.1:12000"
        with self.assertRaises(RuntimeError):
            runtime.ensure_primary()
        self.http.assert_not_called()
        self.process.assert_not_called()

    def test_startup_fails_if_another_listener_wins_the_port(self):
        def competing_start(*args, **kwargs):
            self.listen(8787, body=summary(service=PRIVATE))
            return self.process.return_value

        self.process.side_effect = competing_start
        with self.assertRaises(RuntimeError) as err:
            runtime.ensure_primary()
        self.assertNotIn(PRIVATE, str(err.exception))
        self.process.assert_called_once()
        self.process.return_value.terminate.assert_not_called()
        self.process.return_value.kill.assert_not_called()

    def test_inspection_failure_and_missing_installation_prevent_launch(self):
        self.inspection.side_effect = PermissionError(PRIVATE)
        with self.assertRaises(RuntimeError) as err:
            runtime.ensure_primary()
        self.assertNotIn(PRIVATE, str(err.exception))
        self.inspection.side_effect = None
        self.files.return_value = False
        with self.assertRaises(RuntimeError):
            runtime.ensure_primary()
        self.process.assert_not_called()

    def test_startup_failure_or_timeout_does_not_retry_or_signal_process(self):
        for exit_code in (2, None):
            with self.subTest(exit_code=exit_code):
                self.process.reset_mock()
                self.process.return_value.poll.return_value = exit_code
                with self.assertRaises(RuntimeError):
                    runtime.ensure_primary()
                self.process.assert_called_once()
                self.process.return_value.terminate.assert_not_called()
                self.process.return_value.kill.assert_not_called()


if __name__ == "__main__":
    unittest.main()
