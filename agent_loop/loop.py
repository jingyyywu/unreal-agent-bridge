import json
import llm
import tools
import transport
import os, time
import re

ALWAYS_OK = {"Vector", "Rotator", "Transform", "LinearColor", "Name", "Text"}

REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

HARD_RULES = """HARD RULES (enforced by the executor, not optional):
1. You cannot execute anything until you have looked up at least one class with the catalog_lookup TOOL. Until then unreal_exec is not available to you.
2. Every `unreal.<Class>` your script uses must have been looked up with catalog_lookup in this run, or unreal_exec rejects the script without running it.
3. If you do not know which class or method to use, call catalog_search with your intent in plain words; it returns `Class.method | typed signature`. Then catalog_lookup the class.
4. One intent = one op_id. Reuse the op_id only when retrying the same intent; a new intent gets a new op_id.
5. Verify every write in the same script: after setting a property or calling a setter, read the value back and print it. If it did not change, the call was a silent no-op (engine setters often do nothing on Static/Stationary components in the editor): do not report success; set it with set_editor_property('<property>', value) instead and read it back again. A script that prints nothing proves nothing. (Checked on the editor state, not by the executor.)
6. In the editor, change state through properties, not runtime setters: when the catalog lists a property for what you want to change, use obj.set_editor_property('<property>', value), also for properties marked Read-Only (that flag only forbids direct assignment). Use set_* methods only for transforms (location, rotation, scale) and for things that are not properties. Then apply rule 5.
7. When an unreal_exec result says the operation "belongs to the user" (saving, loading or creating levels, deleting, renaming or moving assets, console or undo commands), do not try another way of doing it. Finish the undoable part, then stop and hand that step to the user in one executable sentence naming the exact action and target (e.g. "press Ctrl+S to save Main", "delete /Game/X/BP_Temp in the Content Browser"), and end your turn.
8. The plan is the user's card. Before the first unreal_exec, call set_plan with a short title and the steps in the user's words (1 to 7 outcomes the user cares about; lookups and compiles are not steps). Tag every unreal_exec with the step(s) it does (`step`, or `steps` for several): the card derives each row's status from what actually ran; an untagged script runs but updates no row. When the plan changes (the user drops a step, a step turns out impossible), call set_plan again with the new list; rows that already ran keep their result. Never send a placeholder script (a print, a comment) to get a step marked finished. Do the steps in order, one script per step.
9. Every unreal_exec result carries `plan`: the status of every step, as the user sees it. When the work is done, call finish(note); if steps are still failed, not started, or handed to the user without telling them, the first finish comes back with that list so you can retry, ask, or finish again with a note that says what was left and why (the second finish is accepted as it is). Call ask_user(question) when you need the user's answer to go on (the job stays open; the answer arrives as the next message). A plain text reply does not end the turn and is sent back. The note is your report in the user's words: what you did, what could not be done and why. When your turn budget runs out, or you make the same call with the same result a third time, the loop stops you and asks the user whether to continue; the answer arrives as the next message with a fresh budget.
Workflow: set_plan -> catalog_search -> catalog_lookup -> unreal_exec(step=N) -> read the plan in the result -> continue, or finish.
"""


def load_skill_docs():
    parts = [HARD_RULES,
             "You are an agent that operates the Unreal Engine editor through tools. "
             "The documents below are your operating manual; follow them.\n"]
    for rel in ("skills/MODE.md", "skills/SKILL.md", "skills/recipes/INDEX.md"):
        path = os.path.join(REPO, rel)
        with open(path, encoding="utf-8") as f:
            parts.append(f"===== {rel} =====\n{f.read()}")
    return "\n\n".join(parts)

SYSTEM = load_skill_docs()

def validate(name, args, looked_up, planned=True):
    if name != "unreal_exec":
        return None
    if not planned:
        return ("REJECTED, script was NOT executed: call the TOOL set_plan first (a short title and the "
                "steps in the user's words), then resend the script with its step number.")
    script = args.get("script", "")
    if "import unreal" not in script:
        return "REJECTED, script was NOT executed: script must start with `import unreal`. Fix it and resend."
    used = set(re.findall(r"unreal\.([A-Z]\w+)", script))
    missing = used - looked_up - ALWAYS_OK
    if missing:
        return ("REJECTED, script was NOT executed. You must call the TOOL catalog_lookup "
                "(not unreal_exec) for: " + ", ".join(sorted(missing)) + ". Running unreal_exec "
                "with a script named lookup_* does not count. If you do not know which class to "
                "use, call catalog_search with your intent in words first. Then resend the script.")
    return None


def _turn_end_reminder(unresolved):
    """Sent back with a text reply: the model decides how the job ends, in a tool call."""
    if unresolved:
        return ("Your turn is not over: a text reply does not end the job. Steps not settled: " +
                "; ".join(unresolved) + ". Do them, call ask_user(question) if you need the user's answer, or "
                "finish(note) with a note that says what was left and why.")
    return "Your turn is not over: a text reply does not end the job. Every step is settled: call finish(note) with your report."


def _budget_question(turns):
    """The loop's own question when the budget runs out in a session: the user judges big job or stuck."""
    still = tools.EXECUTOR.unresolved() if not tools.EXECUTOR.plan_complete() else []
    open_steps = {int(u.split(".")[0]) for u in still if u[:1].isdigit()}     # "2. second (not started)"
    done = [p["label"] for p in tools.EXECUTOR.plan_state()
            if p["status"] != "waiting" and p["step"] not in open_steps]
    return (f"I have used {turns} turns on this instruction. Done: {', '.join(done) or 'none'}. "
            f"Still open: {'; '.join(still) or 'none'}. Shall I continue?")

SAFETY = True   # eval ablation: False = no validate, no progressive exposure, no dedupe
VERBOSE = True  # eval sets False: no per-step prints


def _say(msg):
    if VERBOSE:
        print(msg)


class Session:
    """One conversation with the model across many instructions (run.py).
    A job (one run, one card in the Monitor) stays OPEN while the model waits
    for an answer: the model calls ask_user, the user's next message
    continues the same run, same plan, same undo marker. The job closes when
    the model calls finish. The harness never guesses from the text."""

    def __init__(self):
        self.id = f"s-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        self.history = []        # the whole conversation; the system prompt goes in once
        self.looked_up = set()   # classes looked up in the current job
        self.planned = False     # set_plan called in the current job
        self.seen = {}           # (tool, args) -> (result, repeats) in the current job: the repeat detector
        self.open = False        # a run is open (running or waiting for the user)
        self._presence = None    # the attach socket: the editor knows this process is alive while it is open

    def attach(self):
        """Presence: one TCP connection kept open for the life of the session.
        The editor ties this session's cards to it; if this process dies for any
        reason, the operating system closes the socket and the editor finishes
        the open job at once. Done by run(), only for a session the caller
        keeps (the eval runs without one); made again when the editor that
        accepted it is gone (restarted)."""
        if self._presence is not None and transport.presence_alive(self._presence):
            return
        if self._presence is not None:
            try:
                self._presence.close()
            except Exception:
                pass
            self._presence = None
            _say("(the editor went away: attaching the presence again)")
        tools.EXECUTOR.session = self.id
        try:
            self._presence = transport.attach(self.id)
        except Exception as e:           # no editor yet: the session still works, cards are not tied
            _say(f"(no presence connection to the editor: {e})")


def close_session(session):
    """The user left (exit, Ctrl+C): a job still open is closed so its card
    finishes instead of waiting forever; untouched steps stay "not started"."""
    if session is not None and session.open:
        session.open = False
        tools.EXECUTOR.end_run("session")


def run(task, max_steps=50, stats=None, session=None):
    """One instruction. The model ends the job itself with finish(note); the
    first finish with unsettled steps (failed, not started, handed to the
    user without telling them) comes back with that list, the second is
    accepted as it is; ask_user keeps the job open for the user's answer
    (with a Session the next message continues it; the eval has no user, so
    the job closes). A text reply is sent back with the unresolved steps. The
    loop stops the model when the
    budget runs out or it repeats a call with the same result: in a session
    the user is asked whether to continue (the job waits, the next message
    resumes it with a fresh budget); without a Session (run_eval.py) the job
    closes. harness_eval.py runs with a Session, so there the job waits."""
    stats = stats if stats is not None else {}
    stats.update({"steps": 0, "exec_calls": 0, "rejections": 0, "hit_max_steps": False, "asked_user": False, "finish_refused": 0, "repeated": False})
    tools.EXECUTOR.dedupe = SAFETY
    s = session or Session()
    if session is not None:
        s.attach()
    if s.open:
        tools.EXECUTOR.resume_run()         # the answer to the model's question: same run, same card
    else:
        s.looked_up, s.planned, s.seen = set(), False, {}
        tools.EXECUTOR.begin_run(task)      # one job = one run; the card appears with the plan or the first script
        s.open = True
    if not s.history:
        s.history.append({"role": "system", "content": SYSTEM})
    s.history.append({"role": "user", "content": task})
    messages = s.history

    def close(reason=""):
        s.open = False
        summary = tools.EXECUTOR.end_run(reason) or {}
        if summary.get("card"):
            _say("run summary: " + summary.get("text", ""))

    def stop(question, reason, text):
        """The loop stopped the model (budget, repeat): the user decides in a session, the eval closes."""
        if session is not None:
            messages.append({"role": "assistant", "content": question})   # the model sees what it asked when the answer comes
        _save_trace(messages)                                             # the trace holds the question too
        if session is not None:
            tools.EXECUTOR.wait_for_user(question)                        # the job stays open; the next message continues it
            return question
        close(reason)
        return text

    for step in range(max_steps):
        # Progressive tool exposure: no execution tool until at least one lookup.
        available = tools.TOOLS if (s.looked_up or not SAFETY) else [t for t in tools.TOOLS if t["function"]["name"] != "unreal_exec"]
        stats["steps"] = step + 1
        msg = llm.chat(messages, available)
        messages.append(msg)
        if not msg.tool_calls:
            # A text reply never ends the job: the model decides with finish or ask_user (rule 9).
            unresolved = tools.EXECUTOR.unresolved() if not tools.EXECUTOR.plan_complete() else []
            _say(f"[step {step}] text only, sent back; unresolved: {unresolved}")
            messages.append({"role": "user", "content": _turn_end_reminder(unresolved)})
            continue

        finished, asked = None, None      # the model's decision on the job; finish is checked against the plan once
        repeated = None                   # a call made a third time with the same result: the model is looping
        for call in msg.tool_calls:
            name = call.function.name
            args = json.loads(call.function.arguments)
            _say(f"[step {step}] {name}({json.dumps(args)[:200]})")

            problem = validate(name, args, s.looked_up, s.planned) if SAFETY else None
            if name == "unreal_exec":
                stats["exec_calls"] += 1
            if name == "finish" and len(msg.tool_calls) > 1:
                problem = "REJECTED: finish must be the only call in its message (send the other calls first)"
            elif name == "finish":
                problem = tools.EXECUTOR.finish_check()
                if problem:
                    problem = "REJECTED, the job is not finished: " + problem
                    stats["finish_refused"] = stats.get("finish_refused", 0) + 1
            if problem:
                stats["rejections"] += 1
                _say(f"    -> {problem}")
                result = problem
            else:
                result = tools.dispatch(name, args)
                if name == "catalog_lookup" and not str(result).startswith("not found"):
                    s.looked_up.add(args["class_name"])
                if name == "set_plan" and str(result).startswith("plan set"):
                    s.planned = True
                if name == "finish":
                    finished = str(args.get("note", ""))
                if name == "ask_user":
                    asked = str(args.get("question", ""))
                _say(f"    -> {str(result)[:300]}")

            # Repeat detector: the same call with the same result is annotated once, the second time the turn ends.
            key = (name, json.dumps(args, sort_keys=True))
            before, times = s.seen.get(key, (None, 0))
            if before == str(result):
                s.seen[key] = (before, times + 1)
                if times == 0:
                    result = str(result) + " (repeat: you already made this exact call in this job and got this same result)"
                else:
                    repeated = f"{name}({json.dumps(args)[:200]})"
            else:
                s.seen[key] = (str(result), 0)

            messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": str(result),
            })

        if finished is not None or asked is not None:
            _save_trace(messages)
            spoken = (msg.content or "").strip()          # a remark next to the call is shown too
            if finished is not None:
                close()                                       # the contract was met: the note is the report
                return finished + (chr(10) + spoken if spoken and spoken not in finished else "")
            stats["asked_user"] = True
            if session is not None and not tools.EXECUTOR.plan_complete():
                tools.EXECUTOR.wait_for_user(asked)      # the job stays open; the user's next message continues it
                return asked
            # asked with the contract already met (conversation), or with nobody to answer (the eval)
            close()
            return asked
        if repeated is not None:
            stats["repeated"] = True
            return stop(f"I am repeating myself: {repeated}; shall I continue?", "repeat", "stopped: repeating the same call")

    stats["hit_max_steps"] = True
    return stop(_budget_question(max_steps), "max_steps", "stopped: max steps reached")


def _save_trace(messages):
    os.makedirs("logs", exist_ok=True)
    path = os.path.join("logs", time.strftime("%Y%m%d-%H%M%S") + ".json")
    dump = [m if isinstance(m, dict) else m.model_dump() for m in messages]
    with open(path, "w", encoding="utf-8") as f:
        json.dump(dump, f, ensure_ascii=False, indent=1)
    _say(f"trace saved: {path}")

