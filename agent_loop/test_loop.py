"""
Offline tests for the loop's turn logic (agent_loop/loop.py). No model, no
editor: a scripted fake model and the executor on a FakeEditor.

    python agent_loop/test_loop.py

What is covered: the plan as the user's card. finish is the model's decision:
the first finish with unsettled steps (failed, not started, handed over
without asking) comes back with the list, the second is accepted; a text
reply is sent back; ask_user keeps the job open and the next message
continues the SAME run; an untagged script runs but updates no row; every
script result carries the plan state; the eval path (no Session) closes on
ask_user. Then the loop's own stops (D5): the budget asks the user to continue
in a session and closes without one; a call repeated with the same result is
annotated once and ends the turn the second time; finish must be alone in its
message (m1); the presence is attached again when the editor restarted (S4).
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("OPENROUTER_API_KEY", "offline-test")   # config.py insists on it
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "bridge"))
import loop  # noqa: E402
import tools  # noqa: E402
import executor  # noqa: E402
from test_executor import FakeEditor, SPAWN  # noqa: E402


class _Fn:
    def __init__(self, name, args):
        self.name, self.arguments = name, json.dumps(args)


class _Call:
    def __init__(self, i, name, args):
        self.id, self.function = f"call_{i}", _Fn(name, args)


class Msg:
    """What llm.chat returns: content and tool_calls, plus model_dump for the trace."""

    def __init__(self, content=None, calls=None):
        self.content = content
        self.tool_calls = [_Call(i, n, a) for i, (n, a) in enumerate(calls or [])] or None

    def model_dump(self):
        return {"role": "assistant", "content": self.content,
                "tool_calls": [{"id": c.id, "name": c.function.name, "arguments": c.function.arguments}
                               for c in (self.tool_calls or [])]}


def plan(title, *steps):
    """('label', anything) pairs -> the set_plan call. The second element is the old 'op' of the
    2026-09-09 contract; the executor ignores it (a step is its label), so the scripted models
    below still read as they were written."""
    return ("set_plan", {"title": title, "steps": [l for l, _op in steps]})


def exec_step(op_id, step):
    return ("unreal_exec", {"script": SPAWN, "op_id": op_id, "step": step})


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.editor = FakeEditor()
        self.editor.on_script = self._spawn
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)                       # _save_trace writes logs/ under cwd
        tools.EXECUTOR = executor.Executor(send=self.editor.send, audit_path=os.path.join(self.tmp.name, "audit.jsonl"),
                                           post=self.editor.post, run_update=self.editor.run_update,
                                           answer=self.editor.answer)
        self.scripted = []
        loop.llm.chat = lambda messages, available: self.scripted.pop(0)
        loop.transport.attach = lambda session_id: object()   # never touch a live editor from the tests
        loop.transport.presence_alive = lambda sock: True
        loop.VERBOSE = False
        loop.SAFETY = False                           # validate / progressive exposure are not under test here
        self.n = 0

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def _spawn(self, script):
        self.n += 1
        self.editor.spawn(f"PointLight_{self.n}")
        return {"success": True, "output": ["ok"], "error": ""}

    def steps(self):
        return [s["status"] for s in self.editor.cards[-1]["steps"]]

    def tool_results(self, s):
        return [m["content"] for m in s.history if isinstance(m, dict) and m.get("role") == "tool"]

    def last_trace(self):
        names = sorted(os.listdir("logs"))
        with open(os.path.join("logs", names[-1]), encoding="utf-8") as f:
            return json.load(f)

    def reminders(self, s):
        return [m["content"] for m in s.history if isinstance(m, dict) and m.get("role") == "user"
                and m["content"].startswith("Your turn is not over")]

    def test_finish_is_accepted_and_an_unstarted_step_reads_skipped(self):
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("One light", ("spawn it", "todo"), ("colour it", "skip")), exec_step("a", 1)]),
                         Msg(calls=[("finish", {"note": "The light is in; colouring was skipped as you asked."})]),
                         Msg(calls=[("finish", {"note": "The light is in; colouring was skipped as you asked."})])]
        out = loop.run("spawn a light", session=s)
        self.assertEqual(out, "The light is in; colouring was skipped as you asked.")
        refused = [r for r in self.tool_results(s) if r.startswith("REJECTED, the job is not finished")]
        self.assertEqual(len(refused), 1, "the unstarted step is shown once; the second finish is accepted")
        self.assertFalse(s.open)
        self.assertEqual(self.editor.cards[-1]["state"], "finished")
        self.assertEqual(self.steps(), ["done", "skipped"])
        self.assertEqual(self.editor.posts[-1][1], ["Keep", "Undo all"])

    def test_finish_is_refused_while_a_todo_step_is_not_started(self):
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("Two lights", ("first", "todo"), ("second", "todo")), exec_step("a", 1)]),
                         Msg(calls=[("finish", {"note": "Done."})]),
                         Msg(calls=[exec_step("b", 2)]),
                         Msg(calls=[("finish", {"note": "Both lights are in."})])]
        stats = {}
        out = loop.run("two lights", stats=stats, session=s)
        self.assertEqual(out, "Both lights are in.")
        refused = [r for r in self.tool_results(s) if r.startswith("REJECTED, the job is not finished")]
        self.assertEqual(len(refused), 1)
        self.assertIn("2. second (not started)", refused[0])
        self.assertEqual(stats["finish_refused"], 1)
        self.assertEqual(self.steps(), ["done", "done"])

    def test_a_failed_step_needs_a_decision_before_finish(self):
        s = loop.Session()
        boom = lambda script: {"success": False, "output": [], "error": "Traceback: boom"}
        self.scripted = [Msg(calls=[plan("Light and banana", ("light", "todo"), ("banana", "todo")), exec_step("a", 1)]),
                         Msg(calls=[exec_step("b", 2)]),                                     # fails
                         Msg(calls=[("finish", {"note": "Light in, banana failed."})]),     # refused: decide
                         Msg(calls=[plan("Light and banana", ("light", "todo"), ("banana", "skip"))]),
                         Msg(calls=[("finish", {"note": "Light in; banana does not exist, skipped."})])]
        on_ok = self.editor.on_script
        calls = {"n": 0}

        def on(script):
            calls["n"] += 1
            return on_ok(script) if calls["n"] == 1 else boom(script)
        self.editor.on_script = on
        out = loop.run("light and banana", session=s)
        self.assertEqual(out, "Light in; banana does not exist, skipped.")
        refused = [r for r in self.tool_results(s) if r.startswith("REJECTED, the job is not finished")]
        self.assertEqual(len(refused), 1)
        self.assertIn("failed: retry it", refused[0])
        self.assertIn("a second finish is accepted", refused[0])
        self.assertEqual(self.steps(), ["done", "failed"], "tried, failed, then given up: the card keeps the honest result")
        self.assertEqual(self.editor.cards[-1]["state"], "finished")

    def test_untagged_script_runs_but_updates_no_row(self):
        """The plan contract of 2026-09-09 refused untagged and out-of-plan scripts; since 2026-09-10 they
        run, the note says which row was not updated, and the card is derived from the tagged ones."""
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("Lights", ("first", "todo"), ("banana", "todo")), exec_step("x", 2)]),
                         Msg(calls=[("unreal_exec", {"script": SPAWN, "op_id": "y"})]),
                         Msg(calls=[exec_step("a", 1)]),
                         Msg(calls=[("finish", {"note": "Done."})])]
        loop.run("lights", session=s)
        results = self.tool_results(s)
        self.assertTrue(json.loads(results[1])["success"])
        self.assertIn("untagged", json.loads(results[2])["note"])
        self.assertEqual(len(self.editor.sent), 3, "every script reached the editor")
        self.assertEqual(self.steps(), ["done", "done"])

    def test_every_result_carries_the_plan_state(self):
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("Lights", ("first", "todo"), ("banana", "skip")), exec_step("a", 1)]),
                         Msg(calls=[("finish", {"note": "Done."})]), Msg(calls=[("finish", {"note": "Done."})])]
        loop.run("lights", session=s)
        result = json.loads(self.tool_results(s)[1])
        self.assertEqual(result["plan"], [{"step": 1, "label": "first", "status": "active"},
                                          {"step": 2, "label": "banana", "status": "pending"}])

    def test_text_reply_is_sent_back(self):
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("One light", ("spawn it", "todo")), exec_step("a", 1)]),
                         Msg(content="Done! Anything else?"),
                         Msg(calls=[("finish", {"note": "Done."})])]
        stats = {}
        out = loop.run("spawn a light", stats=stats, session=s)
        self.assertEqual(out, "Done.")
        self.assertEqual(stats["steps"], 3, "the text reply cost one step and came back with the reminder")
        self.assertEqual(len(self.reminders(s)), 1)
        self.assertIn("Every step is settled: call finish", self.reminders(s)[0])

    def test_ask_user_keeps_the_job_open_and_the_answer_continues_it(self):
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("Two lights", ("first", "todo"), ("second", "todo")), exec_step("a", 1)]),
                         Msg(calls=[("ask_user", {"question": "Where should the second one go?"})])]
        out = loop.run("two lights", session=s)
        self.assertEqual(out, "Where should the second one go?")
        self.assertTrue(s.open)
        card = self.editor.cards[-1]
        self.assertEqual(card["state"], "waiting")
        run_id = card["id"]
        self.scripted = [Msg(calls=[exec_step("b", 2)]),
                         Msg(calls=[("finish", {"note": "Both lights are in."})])]
        out = loop.run("at (300,0,300)", session=s)
        self.assertEqual(out, "Both lights are in.")
        self.assertFalse(s.open)
        self.assertEqual(self.editor.cards[-1]["id"], run_id, "same run, same card")
        self.assertEqual(len({c["id"] for c in self.editor.cards}), 1, "no second card was opened")

    def test_finish_is_refused_when_it_is_not_alone_in_its_message(self):
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("Two lights", ("first", "todo"), ("second", "todo")), exec_step("a", 1)]),
                         Msg(calls=[exec_step("b", 2), ("finish", {"note": "Both lights are in."})]),   # m1: refused
                         Msg(calls=[("finish", {"note": "Both lights are in."})])]
        stats = {}
        out = loop.run("two lights", stats=stats, session=s)
        self.assertEqual(out, "Both lights are in.")
        results = self.tool_results(s)
        self.assertEqual(results[3], "REJECTED: finish must be the only call in its message (send the other calls first)")
        self.assertEqual(results[4], "job finished", "the same finish alone in the next message is accepted")
        self.assertEqual(stats["rejections"], 1)
        self.assertEqual(stats["finish_refused"], 0, "not a contract refusal: the contract was met by the other call")
        self.assertFalse(s.open)
        self.assertEqual(self.steps(), ["done", "done"])

    def test_finish_next_to_ask_user_is_refused_and_the_question_goes_on(self):
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("One light", ("spawn it", "todo")), exec_step("a", 1)]),
                         Msg(content="Anything else?", calls=[("finish", {"note": "The light is in."}),
                                                             ("ask_user", {"question": "Anything else?"})])]
        out = loop.run("spawn a light", session=s)
        self.assertEqual(out, "Anything else?", "finish was refused (not alone); ask_user decided the turn")
        self.assertFalse(s.open, "the contract was met: the question is conversation, the job closed")
        self.assertTrue(self.tool_results(s)[2].startswith("REJECTED: finish must be the only call"))

    def test_ask_after_a_complete_plan_is_conversation(self):
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("Two lights", ("first", "todo"), ("second", "todo")),
                                    ("unreal_exec", {"script": SPAWN, "op_id": "a", "steps": [1, 2]})]),
                         Msg(calls=[("ask_user", {"question": "Anything else?"})])]
        out = loop.run("two lights", session=s)
        self.assertEqual(out, "Anything else?")
        self.assertFalse(s.open, "the contract was met: closed, not waiting")
        self.assertEqual(self.editor.cards[-1]["state"], "finished")

    def test_eval_mode_closes_on_ask_user(self):
        self.scripted = [Msg(calls=[plan("One light", ("spawn it", "todo"), ("colour it", "todo")), exec_step("a", 1)]),
                         Msg(calls=[("ask_user", {"question": "Which colour?"})])]
        stats = {}
        out = loop.run("spawn a light", stats=stats)             # no Session: nobody can answer
        self.assertEqual(out, "Which colour?")
        self.assertTrue(stats["asked_user"])
        self.assertEqual(self.editor.cards[-1]["state"], "finished")
        self.assertEqual(self.steps(), ["done", "skipped"])

    def test_max_steps_without_a_session_closes_with_not_started(self):
        self.scripted = [Msg(calls=[plan("Two", ("first", "todo"), ("second", "todo")), exec_step("a", 1)]),
                         Msg(content="thinking..."), Msg(content="still thinking...")]
        stats = {}
        out = loop.run("two lights", max_steps=3, stats=stats)     # the eval: nobody to ask
        self.assertEqual(out, "stopped: max steps reached")
        self.assertTrue(stats["hit_max_steps"])
        self.assertEqual(self.editor.cards[-1]["state"], "finished")
        self.assertEqual(self.steps(), ["done", "pending"], "the loop stopped the model: not started, not skipped")

    def test_max_steps_in_a_session_asks_the_user_and_the_answer_continues_with_a_fresh_budget(self):
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("Two", ("first", "todo"), ("second", "todo")), exec_step("a", 1)]),
                         Msg(content="thinking..."), Msg(content="still thinking...")]
        stats = {}
        out = loop.run("two lights", max_steps=3, stats=stats, session=s)
        self.assertEqual(out, "I have used 3 turns on this instruction. Done: first. "
                              "Still open: 2. second (not started). Shall I continue?")
        self.assertTrue(stats["hit_max_steps"])
        self.assertTrue(s.open, "the job waits for the user's answer")
        card = self.editor.cards[-1]
        self.assertEqual(card["state"], "waiting")
        self.assertIn("Shall I continue?", card["summary"])
        self.assertEqual(s.history[-1], {"role": "assistant", "content": out}, "the model sees its question when the answer comes")
        self.assertEqual(self.last_trace()[-1], {"role": "assistant", "content": out}, "the trace holds the question too")
        run_id = card["id"]
        self.scripted = [Msg(content="on it"), Msg(content="one more"), Msg(calls=[exec_step("b", 2)]),
                         Msg(calls=[("finish", {"note": "Both lights are in."})])]
        out = loop.run("yes, go on", max_steps=3, session=s)
        self.assertEqual(out, "I have used 3 turns on this instruction. Done: first, second. "
                              "Still open: none. Shall I continue?",
                         "a fresh budget of 3: two text turns and the script, then asked again (finish not yet called)")
        self.scripted = [Msg(calls=[("finish", {"note": "Both lights are in."})])]
        out = loop.run("yes", max_steps=3, session=s)
        self.assertEqual(out, "Both lights are in.")
        self.assertFalse(s.open)
        self.assertEqual(self.editor.cards[-1]["id"], run_id, "same run, same card, through both questions")
        self.assertEqual(self.steps(), ["done", "done"])

    def test_max_steps_question_before_any_plan(self):
        s = loop.Session()
        self.scripted = [Msg(content="hmm"), Msg(content="hmm")]
        out = loop.run("do something", max_steps=2, session=s)
        self.assertEqual(out, "I have used 2 turns on this instruction. Done: none. "
                              "Still open: no plan: call set_plan first. Shall I continue?")
        self.assertTrue(s.open)

    REPEAT = " (repeat: you already made this exact call in this job and got this same result)"

    def test_repeated_call_is_annotated_once_then_ends_the_turn_in_a_session(self):
        s = loop.Session()
        look = ("read_recipe", {"name": "INDEX"})
        self.scripted = [Msg(calls=[plan("Two", ("first", "todo"), ("second", "todo")), exec_step("a", 1)]),
                         Msg(calls=[look]), Msg(calls=[look]), Msg(calls=[look]),
                         Msg(calls=[("finish", {"note": "never reached"})])]
        out = loop.run("two lights", session=s)
        self.assertEqual(out, 'I am repeating myself: read_recipe({"name": "INDEX"}); shall I continue?')
        results = self.tool_results(s)
        self.assertFalse(results[2].endswith(self.REPEAT), "the first call is not a repeat")
        self.assertTrue(results[3].endswith(self.REPEAT), "the first repeat is annotated")
        self.assertEqual(results[3][:-len(self.REPEAT)], results[2])
        self.assertEqual(results[4], results[2], "the second repeat ends the turn, nothing more is said to the model")
        self.assertEqual(len(results), 5, "the finish was never asked for")
        self.assertTrue(s.open, "the job waits for the user's answer")
        self.assertEqual(self.editor.cards[-1]["state"], "waiting")
        self.assertEqual(s.history[-1], {"role": "assistant", "content": out})
        self.scripted = [Msg(calls=[exec_step("b", 2)]), Msg(calls=[("finish", {"note": "Both in."})])]
        self.assertEqual(loop.run("yes", session=s), "Both in.")
        self.assertFalse(s.open)

    def test_repeated_call_without_a_session_closes_the_job(self):
        look = ("read_recipe", {"name": "INDEX"})
        self.scripted = [Msg(calls=[plan("Two", ("first", "todo"), ("second", "todo")), exec_step("a", 1)]),
                         Msg(calls=[look]), Msg(calls=[look]), Msg(calls=[look])]
        out = loop.run("two lights")
        self.assertEqual(out, "stopped: repeating the same call")
        self.assertEqual(self.editor.cards[-1]["state"], "finished")
        self.assertEqual(self.steps(), ["done", "pending"], "the loop stopped the model: not started, not skipped")

    def test_repeat_memory_is_per_job_and_a_changed_result_is_not_a_repeat(self):
        s = loop.Session()
        look = ("read_recipe", {"name": "INDEX"})
        same_plan = plan("One", ("spawn it", "todo"))
        self.scripted = [Msg(calls=[same_plan, exec_step("a", 1)]),
                         Msg(calls=[look, look, same_plan, exec_step("b", 1)]),   # repeats inside one message too
                         Msg(calls=[("finish", {"note": "Done."})])]
        loop.run("a light", session=s)
        results = self.tool_results(s)
        self.assertTrue(results[3].endswith(self.REPEAT), "same call, same result, in the same message")
        self.assertTrue(results[4].endswith(self.REPEAT), "set_plan again, same steps, same answer: a repeat")
        self.assertFalse(results[5].endswith(self.REPEAT), "the same script with another op_id: other args, not a repeat")
        self.assertFalse(s.open)
        self.scripted = [Msg(calls=[plan("One", ("spawn it", "todo")), exec_step("b", 1)]),
                         Msg(calls=[look]),
                         Msg(calls=[("finish", {"note": "Done again."})])]
        loop.run("another light", session=s)
        results = self.tool_results(s)
        self.assertFalse(results[-2].endswith(self.REPEAT), "a new job starts with an empty memory")

    def test_presence_is_attached_again_when_the_editor_restarted(self):
        class Sock:
            closed = False

            def close(self):
                self.closed = True
        made = []
        loop.transport.attach = lambda session_id: made.append(Sock()) or made[-1]
        s = loop.Session()
        self.scripted = [Msg(calls=[plan("One", ("spawn it", "todo")), exec_step("a", 1)]),
                         Msg(calls=[("finish", {"note": "Done."})])]
        loop.run("a light", session=s)
        self.assertEqual(len(made), 1)
        self.scripted = [Msg(calls=[plan("One", ("spawn it", "todo")), exec_step("b", 1)]),
                         Msg(calls=[("finish", {"note": "Done."})])]
        loop.run("a light", session=s)
        self.assertEqual(len(made), 1, "the presence is alive: kept")
        loop.transport.presence_alive = lambda sock: False                # the editor went away
        self.scripted = [Msg(calls=[plan("One", ("spawn it", "todo")), exec_step("c", 1)]),
                         Msg(calls=[("finish", {"note": "Done."})])]
        loop.run("a light", session=s)
        self.assertEqual(len(made), 2, "attached again after the restart")
        self.assertTrue(made[0].closed, "the dead socket was closed")
        self.assertIs(s._presence, made[1])
        self.assertEqual(loop.tools.EXECUTOR.session, s.id)


if __name__ == "__main__":
    unittest.main()
