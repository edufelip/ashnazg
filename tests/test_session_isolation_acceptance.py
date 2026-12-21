from __future__ import annotations

import socket
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path

from scripts.session_isolation_acceptance import (
    IsolationError,
    assert_bundle_identity,
    bind_bundle_identity,
    roots,
    write_mock_epoch,
)


class _EpochHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(self.server.epoch.encode("ascii"))


class _EpochServer(socketserver.TCPServer):
    allow_reuse_address = False

    def __init__(self, address, epoch):
        self.epoch = epoch
        super().__init__(address, _EpochHandler)


class SessionIsolationAcceptanceTests(unittest.TestCase):
    def test_same_worktree_sessions_get_distinct_metro_mock_reverse_and_bundle_roots(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = roots(root / "lease-a")
            second = roots(root / "lease-b")
            self.assertNotEqual(first.metro, second.metro)
            self.assertNotEqual(first.mock, second.mock)
            self.assertNotEqual(first.reverse, second.reverse)
            self.assertNotEqual(first.app, second.app)

            bind_bundle_identity(
                first, bundle_id="com.example.branch_a.dev", digest="a" * 64
            )
            bind_bundle_identity(
                second, bundle_id="com.example.branch_b.dev", digest="b" * 64
            )
            assert_bundle_identity(
                first,
                expected="com.example.branch_a.dev",
                observed="com.example.branch_a.dev",
            )
            with self.assertRaisesRegex(IsolationError, "bundle identity"):
                assert_bundle_identity(
                    first,
                    expected="com.example.branch_a.dev",
                    observed="com.example.branch_b.dev",
                )
            with self.assertRaisesRegex(IsolationError, "bundle identity"):
                bind_bundle_identity(
                    first, bundle_id="com.example.branch_b.dev", digest="b" * 64
                )

    def test_real_loopback_mock_epochs_cannot_cross_session_roots(self):
        with tempfile.TemporaryDirectory() as temporary:
            first = roots(Path(temporary) / "lease-a")
            second = roots(Path(temporary) / "lease-b")
            write_mock_epoch(first, "epoch-a")
            write_mock_epoch(second, "epoch-b")
            servers = [_EpochServer(("127.0.0.1", 0), "epoch-a"), _EpochServer(("127.0.0.1", 0), "epoch-b")]
            threads = [
                threading.Thread(target=server.serve_forever, daemon=True)
                for server in servers
            ]
            for thread in threads:
                thread.start()
            try:
                observed = []
                for server in servers:
                    with socket.create_connection(server.server_address, timeout=2) as client:
                        observed.append(client.recv(64).decode("ascii"))
                self.assertEqual(observed, ["epoch-a", "epoch-b"])
                self.assertNotEqual(servers[0].server_address[1], servers[1].server_address[1])
            finally:
                for server, thread in zip(servers, threads):
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=2)

    def test_foreign_identity_marker_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as temporary:
            session = roots(Path(temporary) / "lease")
            marker = session.app / "identity.json"
            marker.write_text('{"bundle_id":"foreign","digest":"' + "f" * 64 + '"}')
            marker.chmod(0o600)
            with self.assertRaisesRegex(IsolationError, "bundle identity"):
                bind_bundle_identity(
                    session, bundle_id="com.example.expected", digest="e" * 64
                )
            self.assertIn("foreign", marker.read_text())


if __name__ == "__main__":
    unittest.main()
