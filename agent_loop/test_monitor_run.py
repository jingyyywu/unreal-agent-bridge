"""
Offline tests for the Monitor's chat entry (agent_loop/monitor_run.py). No
model, no editor: stdin is a StringIO of JSON lines, loop.run and
loop.close_session are fakes, stdout is captured and parsed line by line.

    python agent_loop/test_monitor_run.py

What is covered: the pipe protocol (ready / reply / error / bye lines), an
exception in loop.run becomes an error line and the loop goes on, a raw
non-JSON line is taken as the message text, empty lines are skipped, and
close_session is called exactly once at EOF.
"""
import inspect
import io
import json
import os
import sys
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("OPENROUTER_API_KEY", "offline-test")   # config.py insists on it
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "bridge"))
import config  # noqa: E402
import loop  # noqa: E402
import monitor_run  # noqa: E402


class MonitorRunTests(unittest.TestCase):
    def setUp(self):
        self.calls = []           # texts handed to loop.run, in order
        self.closed = []          # sessions handed to loop.close_session
        self.reply = lambda text: f"echo: {text}"
        self.real = (loop.run, loop.close_session, loop.transport.attach, sys.stdin, config.MODEL)
        loop.run = self._run
        loop.close_session = lambda session: self.closed.append(session)
        loop.transport.attach = lambda session_id: object()   # never touch a live editor from the tests

    def tearDown(self):
        loop.run, loop.close_session, loop.transport.attach, sys.stdin, config.MODEL = self.real

    def _run(self, text, max_steps=15, session=None):
        self.calls.append(text)
        self.max_steps = max_steps
        return self.reply(text)

    def feed(self, *lines, argv=("--model", "test/model")):
        """Run main() on these stdin lines; return the stdout lines as parsed JSON (or raw text)."""
        sys.stdin = io.StringIO("".join(l + "\n" for l in lines))
        out = io.StringIO()
        with redirect_stdout(out):
            monitor_run.main(list(argv))
        result = []
        for line in out.getvalue().splitlines():
            try:
                result.append(json.loads(line))
            except ValueError:
                result.append(line)
        return result

    def test_ready_reply_bye(self):
        out = self.feed(json.dumps({"text": "spawn a light"}))
        self.assertEqual(out[0]["kind"], "ready")
        self.assertTrue(out[0]["session"].startswith("s-"))
        self.assertEqual(out[0]["model"], "test/model")
        self.assertEqual(config.MODEL, "test/model", "the --model choice reached config before any call")
        self.assertEqual(out[1], {"kind": "reply", "text": "echo: spawn a light"})
        self.assertEqual(out[2], {"kind": "bye"})
        self.assertEqual(self.calls, ["spawn a light"])
        self.assertEqual(self.max_steps, 50, "the default budget: the loop's own check-in interval (D5)")

    def test_max_steps_argument_reaches_the_loop(self):
        self.feed(json.dumps({"text": "go"}), argv=("--model", "m", "--max-steps", "7"))
        self.assertEqual(self.max_steps, 7)

    def test_default_max_steps_is_the_loops_default(self):
        self.assertEqual(monitor_run.parser.get_default("max_steps"), 50)
        self.assertEqual(monitor_run.parser.get_default("max_steps"),
                         inspect.signature(self.real[0]).parameters["max_steps"].default,
                         "the chat and run.py give the loop the same budget (loop.run's default)")

    def test_reply_with_newlines_stays_one_line(self):
        self.reply = lambda text: "line one\nline two"
        out = self.feed(json.dumps({"text": "hi"}))
        self.assertEqual(out[1], {"kind": "reply", "text": "line one\nline two"})
        self.assertEqual(len(out), 3, "ready, reply, bye: the newline never split the JSON line")

    def test_exception_becomes_an_error_line_and_the_loop_goes_on(self):
        def flaky(text):
            if text == "boom":
                raise RuntimeError("the model is down")
            return "fine"
        self.reply = flaky
        out = self.feed(json.dumps({"text": "boom"}), json.dumps({"text": "again"}))
        self.assertEqual(out[1], {"kind": "error", "text": "RuntimeError: the model is down"})
        self.assertEqual(out[2], {"kind": "reply", "text": "fine"})
        self.assertEqual(out[3], {"kind": "bye"})
        self.assertEqual(self.calls, ["boom", "again"])
        self.assertEqual(len(self.closed), 1, "the error did not end the session")

    def test_raw_line_is_taken_as_text_and_empty_lines_are_skipped(self):
        out = self.feed("", "   ", "just typed text", json.dumps({"text": "   "}), "{not json")
        self.assertEqual(self.calls, ["just typed text", "{not json"])
        self.assertEqual([o["kind"] for o in out], ["ready", "reply", "reply", "bye"])

    def test_close_session_is_called_once_at_eof(self):
        self.feed(json.dumps({"text": "one"}), json.dumps({"text": "two"}))
        self.assertEqual(len(self.closed), 1)
        self.assertIsInstance(self.closed[0], loop.Session)

    def test_reply_carries_every_text_of_the_turn(self):
        class Msg:                      # what llm.chat appends: an object with role/content, not a dict
            def __init__(self, content):
                self.role, self.content = "assistant", content

        def talkative(text, max_steps=15, session=None):
            session.history.append({"role": "user", "content": text})
            session.history.append(Msg("Here is why: the level is dirty."))     # explanation, then bounced
            session.history.append({"role": "user", "content": "reminder"})
            session.history.append(Msg(None))                                   # a tool-call-only message
            session.history.append({"role": "tool", "content": "{...}"})
            session.history.append(Msg("Please create the level yourself."))    # said next to ask_user
            self.calls.append(text)
            return "Shall I continue?"                                          # ask_user's argument
        loop.run = talkative
        out = self.feed(json.dumps({"text": "build it"}))
        self.assertEqual(out[1]["text"],
                         "Here is why: the level is dirty.\n\nPlease create the level yourself.\n\nShall I continue?")

    def test_reply_does_not_repeat_the_spoken_text_the_loop_already_returns(self):
        class Msg:
            def __init__(self, content):
                self.role, self.content = "assistant", content

        def finishing(text, max_steps=15, session=None):
            session.history.append(Msg("All three lights are placed."))
            self.calls.append(text)
            return "job done: three lights\nAll three lights are placed."   # loop.run: note + spoken
        loop.run = finishing
        out = self.feed(json.dumps({"text": "lights"}))
        self.assertEqual(out[1]["text"], "All three lights are placed.\n\njob done: three lights")

    def test_default_model_is_config_model(self):
        config.MODEL = "some/default"
        out = self.feed(argv=())
        self.assertEqual(out[0]["model"], "some/default")
        self.assertEqual(out[1], {"kind": "bye"})
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
