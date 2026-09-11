"""
Offline tests for the MCP server's presence (bridge/mcp_server.py). No editor:
transport.attach is a fake that records the session id, transport.send is a
fake that fails like a closed editor.

    python bridge/test_mcp_presence.py            (from anywhere; needs the mcp package)

What is covered: the server owns a session id "s-mcp-..." and the executor
carries it; _ensure_presence() attaches once and reuses the socket; a socket
whose peer closed (the editor restarted) is re-attached on the next call; a
failed attach never raises and is retried on the next call; a tool that
reports an unreachable editor drops the socket so the next call attaches
again; an exception that is not a connectivity error keeps the presence.
"""
import os
import socket
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("OPENROUTER_API_KEY", "offline-test")
sys.path.insert(0, HERE)
import transport  # noqa: E402

ATTACHED = []                        # session ids handed to the fake attach, in order
PEERS = []                           # the "editor" end of every fake attach, in order


def fake_attach(session_id, timeout=35.0):
    """A real socket pair, so the liveness check (select + peek) behaves as
    with the editor: closing the peer end is an editor restart."""
    ATTACHED.append(session_id)
    a, b = socket.socketpair()
    PEERS.append(b)
    return a


transport.attach = fake_attach       # before the import: mcp_server must not reach a live editor
import mcp_server  # noqa: E402


def unreachable(*args, **kwargs):
    raise OSError("[WinError 10061] No connection could be made")


class McpPresenceTests(unittest.TestCase):
    def setUp(self):
        ATTACHED.clear()
        PEERS.clear()
        mcp_server._presence = None
        transport.attach = fake_attach
        self.tmp = tempfile.TemporaryDirectory()
        mcp_server.EXECUTOR._audit_path = os.path.join(self.tmp.name, "audit.jsonl")
        self.real_send, self.real_exec_send = mcp_server._send, mcp_server.EXECUTOR._send

    def tearDown(self):
        mcp_server._send, mcp_server.EXECUTOR._send = self.real_send, self.real_exec_send
        mcp_server._drop_presence()
        for peer in PEERS:
            peer.close()
        self.tmp.cleanup()

    def test_session_id_is_owned_by_the_server(self):
        self.assertTrue(mcp_server.SESSION_ID.startswith("s-mcp-"))
        self.assertEqual(mcp_server.EXECUTOR.session, mcp_server.SESSION_ID)
        self.assertEqual(ATTACHED, [], "nothing attaches at import: the editor may not be running yet")

    def test_ensure_presence_attaches_once_and_retries_after_a_drop(self):
        mcp_server._ensure_presence()
        mcp_server._ensure_presence()
        self.assertEqual(ATTACHED, [mcp_server.SESSION_ID], "one socket for the life of the presence")
        self.assertIsInstance(mcp_server._presence, socket.socket)
        mcp_server._presence.close()     # closed before forgetting it: no leaked descriptor in the test
        mcp_server._presence = None
        mcp_server._ensure_presence()
        self.assertEqual(len(ATTACHED), 2, "a dropped socket is re-attached on the next call")

    def test_closed_socket_counts_as_no_presence(self):
        mcp_server._ensure_presence()
        mcp_server._presence.close()
        mcp_server._ensure_presence()
        self.assertEqual(len(ATTACHED), 2)

    def test_editor_restarted_between_calls(self):
        # The editor closes its end (restart) while this process keeps a socket
        # with a valid fileno: the next call must notice and attach again.
        mcp_server._ensure_presence()
        old = mcp_server._presence
        self.assertGreaterEqual(old.fileno(), 0)
        PEERS[-1].close()
        self.assertGreaterEqual(old.fileno(), 0, "the descriptor alone does not show the peer close")
        mcp_server._ensure_presence()
        self.assertEqual(len(ATTACHED), 2, "a peer-closed socket is re-attached on the next call")
        self.assertEqual(old.fileno(), -1, "the stale socket was closed")
        self.assertIsNot(mcp_server._presence, old)
        mcp_server._ensure_presence()
        self.assertEqual(len(ATTACHED), 2, "the new socket is alive and reused")

    def test_failed_attach_never_raises_and_is_retried(self):
        transport.attach = unreachable
        mcp_server._ensure_presence()          # no editor: must not raise
        self.assertIsNone(mcp_server._presence)
        transport.attach = fake_attach
        mcp_server._ensure_presence()
        self.assertEqual(ATTACHED, [mcp_server.SESSION_ID])

    def test_ping_drops_the_presence_when_the_editor_is_gone(self):
        mcp_server._ensure_presence()
        sock = mcp_server._presence
        mcp_server._send = unreachable
        out = mcp_server.unreal_ping()
        self.assertIn("cannot reach Unreal", out)
        self.assertIsNone(mcp_server._presence)
        self.assertEqual(sock.fileno(), -1)
        mcp_server._send = lambda script, timeout=35.0: {"success": True, "output": ["pong"], "error": ""}
        self.assertEqual(mcp_server.unreal_ping(), "pong")
        self.assertEqual(len(ATTACHED), 2, "the next tool call attached again")

    def test_exec_drops_the_presence_on_the_executors_unreachable_result(self):
        mcp_server.EXECUTOR._send = unreachable
        out = mcp_server.unreal_exec("import unreal\nprint(1)\n")
        self.assertIn("cannot reach the editor", out)
        self.assertEqual(len(ATTACHED), 1, "the call attached first")
        self.assertIsNone(mcp_server._presence, "then forgot the socket because the editor answered nothing")
        mcp_server.EXECUTOR._send = lambda script: {"success": True, "output": ["1"], "error": ""}
        out = mcp_server.unreal_exec("import unreal\nprint(1)\n")
        self.assertIn('"success": true', out)
        self.assertEqual(len(ATTACHED), 2)
        self.assertIsNotNone(mcp_server._presence)

    def test_exec_keeps_the_presence_on_a_non_connectivity_error(self):
        # An audit write error or a programming error while the editor is alive
        # must not close the attach socket: the editor would finish the open
        # run's card as "disconnected" although this process goes on.
        mcp_server._ensure_presence()
        sock = mcp_server._presence

        def boom(*args, **kwargs):
            raise RuntimeError("not a connectivity problem")

        real_run = mcp_server.EXECUTOR.run
        mcp_server.EXECUTOR.run = boom
        try:
            out = mcp_server.unreal_exec("import unreal\nprint(1)\n")
        finally:
            mcp_server.EXECUTOR.run = real_run
        self.assertIn("cannot reach Unreal", out)
        self.assertIs(mcp_server._presence, sock, "the presence survived")
        self.assertGreaterEqual(sock.fileno(), 0)
        self.assertEqual(len(ATTACHED), 1)


if __name__ == "__main__":
    unittest.main()
