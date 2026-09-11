"""
Offline tests for the MCP server's screenshot tool (bridge/mcp_server.py,
unreal_screenshot / take_screenshot). No editor: transport.attach is a fake
(a socket pair, as in test_mcp_presence.py) and transport.send is a fake
that plays the editor: it reads the file path the script would print, and
either writes a small PNG there (the capture) or writes nothing.

    python bridge/test_mcp_screenshot.py        (from anywhere; needs the mcp package, i.e. the system Python 3.10)

What is covered: the script sent is internal, asks for the requested size
and a file under <saved>/AgentBridge/screenshot-<stamp>.png with forward
slashes; a PNG that appears (also on a later poll, and under a suffixed name
the engine derived from the request) comes back as a FastMCP Image with the
file's bytes; no file within the wait returns an error string naming the
path; a refused script and an unreachable editor return error strings (the
unreachable one drops the presence); the MCP tool itself returns image
content for the client.
"""
import asyncio
import os
import re
import socket
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("OPENROUTER_API_KEY", "offline-test")
sys.path.insert(0, HERE)
import transport  # noqa: E402

PEERS = []


def fake_attach(session_id, timeout=35.0):
    a, b = socket.socketpair()
    PEERS.append(b)
    return a


transport.attach = fake_attach       # before the import: mcp_server must not reach a live editor
import mcp_server  # noqa: E402
from mcp.server.fastmcp import Image  # noqa: E402

PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + b"\x00" * 13 + b"\x00\x00\x00\x00IEND\xaeB`\x82")
PATH_RE = re.compile(r"'screenshot-([0-9]{8}-[0-9]{6}-[0-9]{3})\.png'")


class FakeEditor:
    """transport.send as the editor would answer: runs nothing, but reports the
    path the script computes (saved_dir/AgentBridge/screenshot-<stamp>.png,
    forward slashes) and, when told to, writes the capture there after a delay."""

    def __init__(self, saved_dir, write=True, delay=0.0, suffix=""):
        self.saved_dir, self.write, self.delay, self.suffix = saved_dir, write, delay, suffix
        self.scripts = []

    def __call__(self, script, timeout=35.0):
        self.scripts.append(script)
        m = PATH_RE.search(script)
        if not m:
            return {"success": False, "output": [], "error": "no screenshot path in the script"}
        folder = os.path.join(self.saved_dir, "AgentBridge")
        os.makedirs(folder, exist_ok=True)
        path = os.path.abspath(os.path.join(folder, f"screenshot-{m.group(1)}.png")).replace("\\", "/")
        if self.write:
            target = path[:-4] + self.suffix + ".png"

            def capture():
                with open(target, "wb") as f:
                    f.write(PNG)
            if self.delay:
                threading.Timer(self.delay, capture).start()
            else:
                capture()
        return {"success": True, "output": ["FILE " + path], "error": ""}


class McpScreenshotTests(unittest.TestCase):
    def setUp(self):
        mcp_server._presence = None
        transport.attach = fake_attach
        self.tmp = tempfile.TemporaryDirectory()
        self.real_send = mcp_server._send

    def tearDown(self):
        mcp_server._send = self.real_send
        mcp_server._drop_presence()
        for peer in PEERS:
            peer.close()
        PEERS.clear()
        self.tmp.cleanup()

    def test_script_is_internal_and_names_size_and_file(self):
        editor = FakeEditor(self.tmp.name)
        mcp_server._send = editor
        mcp_server.take_screenshot(640, 360, wait=1.0)
        self.assertEqual(len(editor.scripts), 1)
        script = editor.scripts[0]
        self.assertTrue(script.startswith("# agentbridge:internal\n"), "kept out of the Monitor, no card row")
        self.assertIn("take_high_res_screenshot(640, 360, _p)", script)
        self.assertIn("unreal.Paths.project_saved_dir()", script)
        self.assertIn("'AgentBridge'", script)
        self.assertIn(".replace(chr(92), '/')", script, "forward slashes: the engine keeps a path only when it has a '/'")
        self.assertTrue(PATH_RE.search(script))

    def test_png_comes_back_as_an_image(self):
        mcp_server._send = FakeEditor(self.tmp.name)
        out = mcp_server.take_screenshot(wait=1.0)
        self.assertIsInstance(out, Image, out)
        self.assertEqual(out.data, PNG)
        self.assertEqual(out._mime_type, "image/png")
        self.assertTrue(os.path.isdir(os.path.join(self.tmp.name, "AgentBridge")))

    def test_file_written_on_a_later_frame_is_waited_for(self):
        mcp_server._send = FakeEditor(self.tmp.name, delay=0.4)
        out = mcp_server.take_screenshot(wait=3.0)
        self.assertIsInstance(out, Image, out)
        self.assertEqual(out.data, PNG)

    def test_suffixed_file_from_the_same_request_is_accepted(self):
        mcp_server._send = FakeEditor(self.tmp.name, suffix="_00000")
        out = mcp_server.take_screenshot(wait=1.0)
        self.assertIsInstance(out, Image, out)

    def test_no_file_within_the_wait_is_an_error_string(self):
        mcp_server._send = FakeEditor(self.tmp.name, write=False)
        out = mcp_server.take_screenshot(wait=0.3)
        self.assertIsInstance(out, str)
        self.assertIn("no screenshot appeared at", out)
        self.assertIn("AgentBridge/screenshot-", out)
        self.assertNotIn("\\", out.split(" within ")[0], "the path is reported as the editor printed it")

    def test_refused_script_is_an_error_string(self):
        mcp_server._send = lambda script, timeout=35.0: {"success": False, "output": [], "error": "NameError: unreal"}
        out = mcp_server.take_screenshot(wait=0.3)
        self.assertIsInstance(out, str)
        self.assertIn("screenshot not requested", out)
        self.assertIn("NameError", out)

    def test_unreachable_editor_drops_the_presence(self):
        def unreachable(*args, **kwargs):
            raise OSError("[WinError 10061] No connection could be made")
        mcp_server._send = unreachable
        out = mcp_server.take_screenshot(wait=0.3)
        self.assertIsInstance(out, str)
        self.assertIn("cannot reach Unreal", out)
        self.assertIsNone(mcp_server._presence)

    def test_the_mcp_tool_returns_image_content(self):
        mcp_server._send = FakeEditor(self.tmp.name)
        real_wait = mcp_server.SCREENSHOT_WAIT
        mcp_server.SCREENSHOT_WAIT = 1.0
        try:
            result = asyncio.run(mcp_server.mcp.call_tool("unreal_screenshot", {"width": 320, "height": 180}))
        finally:
            mcp_server.SCREENSHOT_WAIT = real_wait
        blocks = result[0] if isinstance(result, tuple) else result
        self.assertEqual([b.type for b in blocks], ["image"])
        self.assertEqual(blocks[0].mimeType, "image/png")
        tools = {t.name: t for t in asyncio.run(mcp_server.mcp.list_tools())}
        self.assertIn("unreal_screenshot", tools)
        self.assertEqual(sorted(tools["unreal_screenshot"].inputSchema["properties"]), ["height", "width"])


if __name__ == "__main__":
    unittest.main()
