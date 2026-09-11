"""
Integration test for the job protocol (plugin v0.3). Editor must be open.

    python bridge/test_jobs.py            # parts 1, 2, 3, 5, 7, 8, 9, 10, 10b, 11, 13, 4b, 4c: no human needed, exit code = result
    python bridge/test_jobs.py modal      # part 4: opens a real modal dialog; someone must click OK
    python bridge/test_jobs.py decide     # part 6: a real question in the Monitor; someone must click a button
    python bridge/test_jobs.py chat       # part 12: the built-in agent through the chat door (one model call, costs money)

1. send() over the job protocol: a print script returns success with a job id
2. a script that sleeps 3 s is waited for (old path: 35 s of silence, this path:
   status shows running, then done); the answer is the classic v1 line
3. the v1 request format (no "op") still works on the same port
4. modal: a script opens an editor dialog; status must report modal=true with
   the window title within a poll, send() must return BLOCKED after the modal
   grace period (progress windows are modal too and vanish by themselves), and
   result() must deliver the script's outcome after the dialog is closed
5. ask/answer: a question is accepted, reported waiting_user, answered, reported answered
6. decide: a real question in the Monitor, someone clicks (needs a human)
7. notice: a titled single-button banner (the run summary) that nobody waits for
8. end-of-run "Undo all": a question with an undo target; the plugin undoes above the
   marker on the answer and reports the outcome (verified on the level)
9. run cards: the run op upserts a card (running, then finished, same id), refuses a
   request without an id, and a question with "run" is answered through the same path
10. auto-keep: a Keep / Undo all question stays pending while the undo history is
   untouched and is answered Keep by the plugin once a transaction is added
10b. click-time re-check (m4, plugin 0.4.1): an "Undo all" answered after the history
   moved (but possibly before the 0.5 s poll noticed) becomes the automatic Keep;
   the transaction added after the question survives
11. presence: the attach connection is the agent's presence; closing it makes the
   editor finish the session's running cards (checked in the editor log)
12. chat: the "chat" test door sends a message like the Monitor's input box; the
   plugin spawns the built-in agent, the reply comes back through the pipe, the
   session dot is on meanwhile, and "new" ends the process before the 5 s terminate
13. plugin doors (0.4.1): a node placed with graph_name="UserConstructionScript" is in
   that graph's dump and not in the EventGraph's, is listable and removable there;
   override_inherited_component_property on a child Blueprint returns "" for an
   inherited component, "unknown component: ..." for a wrong name, and the child
   compiles; the test assets are deleted at the end
Everything is verified at the execution end: the values come from the plugin.
"""
import sys
import time

import transport

failures = []


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        failures.append(what)


print("1. send() over the job protocol")
t0 = time.time()
r = transport.send("print('hello from a job')")
dt = time.time() - t0
check(r.get("success") is True, f"success (in {dt * 1000:.0f} ms)")
check(r.get("job", "").startswith("j-"), f"job id present: {r.get('job')}")
check(any("hello from a job" in l for l in r.get("output", [])), "output captured")

print("2. a 3 s script is waited for, with visible status transitions")
sub = transport.submit("import time\ntime.sleep(3)\nprint('slept')")
check(sub.get("accepted") is True, f"submit accepted: {sub}")
job = sub["job"]
seen = []
t0 = time.time()
while time.time() - t0 < 10:
    s = transport.status(job)
    if not seen or seen[-1] != s["state"]:
        seen.append(s["state"])
        print(f"       {time.time() - t0:4.1f}s state={s['state']} running_for={s.get('running_for', 0):.1f} "
              f"heartbeat={s.get('heartbeat')} stalled={s.get('game_thread_stalled_s', 0):.1f} modal={s.get('modal')} {s.get('modal_title', '')}")
    if s["state"] == "done":
        break
    time.sleep(0.2)
check("running" in seen and seen[-1] == "done", f"states seen: {seen}")
res = transport.result(job)
check(res.get("success") is True and any("slept" in l for l in res.get("output", [])), "result delivered after completion")
check(time.time() - t0 >= 3.0, "took at least the 3 s the script needed")

print("3. the v1 request format still works")
legacy = transport.request({"script": "print('legacy path')"})
check(legacy.get("success") is True and "job" not in legacy, f"legacy reply: {legacy}")

print("5. ask/answer: a question reaches the Monitor and its answer comes back through status")
q = transport.request({"op": "ask", "question": "test question: pick Keep", "options": ["Undo", "Keep"]})
check(q.get("accepted") is True and q.get("question", "").startswith("q-"), f"ask accepted: {q}")
qid = q["question"]
s = transport.request({"op": "status", "job": qid})
check(s.get("state") == "waiting_user", f"status before the click: {s}")
a = transport.request({"op": "answer", "question": qid, "answer": "Keep"})
check(a.get("ok") is True, f"answer op accepted: {a}")


def wait_answered(question_id, limit=5.0):
    """The answer is applied on the game thread (same path as a Monitor click), so give it a frame or two."""
    t = time.time()
    while time.time() - t < limit:
        s = transport.request({"op": "status", "job": question_id})
        if s.get("state") == "answered":
            return s
        time.sleep(0.1)
    return s


s = wait_answered(qid)
check(s.get("state") == "answered" and s.get("answer") == "Keep", f"status after the answer: {s}")

print("7. notice: a titled single-button banner (the run summary) that nobody waits for")
nid = transport.notice("test notice from bridge/test_jobs.py: 2 scripts, both ok.", title="Run finished")
check(nid.startswith("q-"), f"notice accepted: {nid}")
s = transport.request({"op": "status", "job": nid})
check(s.get("state") == "waiting_user", f"notice stays until dismissed: {s}")
a = transport.answer(nid, "Dismiss")
check(a.get("ok") is True, "dismissed through the answer op")
check(wait_answered(nid).get("state") == "answered", "notice recorded as answered")

print("8. end-of-run 'Undo all': the plugin itself undoes everything above the run's marker on the answer")
LABEL = "JobTest_UndoAllLight"
QUERY_LIGHT = ("import unreal\n"
               "def _q():\n"
               "    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
               f"    print('PRESENT', any(a.get_actor_label() == '{LABEL}' for a in eas.get_all_level_actors()))\n"
               "_q()\n")
marker = next((l.split(" ", 1)[1].strip() if " " in l else "" for l in
               transport.send("import unreal\nprint('TOP ' + unreal.AgentBridgeBPLibrary.get_last_transaction_id())\n")["output"]
               if l.startswith("TOP")), None)
check(marker is not None, f"marker taken: {marker[:8] if marker else marker!r}")
r = transport.send("import unreal\n"
                   "def _spawn():\n"
                   "    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
                   "    a = eas.spawn_actor_from_class(unreal.PointLight, unreal.Vector(0, 0, 700))\n"
                   f"    a.set_actor_label('{LABEL}')\n"
                   "_spawn()\n")
check(r.get("success") is True, "one light spawned (one transaction above the marker)")
check(any("PRESENT True" in l for l in transport.send(QUERY_LIGHT)["output"]), "light present before the answer")
uq = transport.post("Run finished (job test): 1 light created. Keep everything, or undo the whole run?",
                    ["Keep", "Undo all"], title="Run finished", undo_to=marker)
check(uq.startswith("q-"), f"question with undo target accepted: {uq}")
a = transport.answer(uq, "Undo all")
check(a.get("ok") is True, "answered 'Undo all' through the answer op")
s = wait_answered(uq)
check(s.get("state") == "answered" and s.get("outcome", "").startswith("undid 1 of 1"), f"plugin outcome: {s.get('outcome')!r}")
check(any("PRESENT False" in l for l in transport.send(QUERY_LIGHT)["output"]), "light gone after the plugin's undo")

print("9. run cards: a run is upserted, its question sits in the card, the answer resolves it")
rid = f"r-jobtest-{int(time.time())}"
card = {"id": rid, "title": "Job test card", "label": "bridge/test_jobs.py part 9", "state": "running",
        "started": time.strftime("%H:%M:%S"), "steps": [{"label": "first step", "status": "done", "attempt": 1},
                                                          {"label": "second step", "status": "active", "attempt": 2}]}
check(transport.run_update(card) is True, "run op accepted (running card)")
card["state"], card["duration_s"] = "finished", 1.5
card["steps"][1]["status"] = "done"
card["summary"] = "2 script(s), 2 ok."
check(transport.run_update(card) is True, "run op accepted (finished card, same id)")
bad = transport.request({"op": "run", "run": {"title": "no id"}})
check(bad.get("ok") is False and bad.get("error"), f"run op without id refused: {bad}")
cq = transport.post("Keep everything, or undo the whole run?", ["Keep", "Undo all"], title="Run finished", undo_to=None, run=rid)
check(cq.startswith("q-"), f"question attached to the card: {cq}")
s = transport.request({"op": "status", "job": cq})
check(s.get("state") == "waiting_user", f"card question pending: {s}")
a = transport.answer(cq, "Keep")
check(a.get("ok") is True, "answered Keep")
s = wait_answered(cq)
check(s.get("state") == "answered" and s.get("answer") == "Keep", f"card question resolved: {s}")

print("10. auto-keep: an open Keep / Undo all is answered Keep by the plugin once the undo history moves")
marker2 = next((l.split(" ", 1)[1].strip() if " " in l else "" for l in
                transport.send("import unreal\nprint('TOP ' + unreal.AgentBridgeBPLibrary.get_last_transaction_id())\n")["output"]
                if l.startswith("TOP")), None)
kq = transport.post("Keep everything, or undo the whole run?", ["Keep", "Undo all"], title="Run finished", undo_to=marker2)
time.sleep(0.8)                                   # the plugin records the stack top on the game thread and starts watching
s = transport.request({"op": "status", "job": kq})
check(s.get("state") == "waiting_user", f"pending while the history is untouched: {s}")
AK = "JobTest_AutoKeepLight"
r = transport.send("import unreal\n"
                   "def _spawn():\n"
                   "    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
                   "    a = eas.spawn_actor_from_class(unreal.PointLight, unreal.Vector(0, 0, 800))\n"
                   f"    a.set_actor_label('{AK}')\n"
                   "_spawn()\n")
check(r.get("success") is True, "one transaction added after the question (like the user's own edit)")
s = wait_answered(kq, limit=5.0)
check(s.get("state") == "answered" and s.get("answer") == "Keep" and "Kept automatically" in s.get("outcome", ""),
      f"auto-kept by the plugin: {s}")
r = transport.send("import unreal\nprint('UNDO', unreal.AgentBridgeBPLibrary.undo_transaction())\n")
check(any("UNDO True" in l for l in r.get("output", [])), "test light undone again (level clean)")

print("10b. click-time re-check (m4): an 'Undo all' that lands after the history moved becomes Keep")
marker3 = next((l.split(" ", 1)[1].strip() if " " in l else "" for l in
                transport.send("import unreal\nprint('TOP ' + unreal.AgentBridgeBPLibrary.get_last_transaction_id())\n")["output"]
                if l.startswith("TOP")), None)
mq = transport.post("Keep everything, or undo the whole run?", ["Keep", "Undo all"], title="Run finished", undo_to=marker3)
time.sleep(0.8)                                   # the plugin records the stack top and starts watching
M4 = "JobTest_ClickRecheckLight"
r = transport.send("import unreal\n"
                   "def _spawn():\n"
                   "    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
                   "    a = eas.spawn_actor_from_class(unreal.PointLight, unreal.Vector(0, 0, 850))\n"
                   f"    a.set_actor_label('{M4}')\n"
                   "_spawn()\n")
check(r.get("success") is True, "the history moved after the question (the user's own edit)")
a = transport.answer(mq, "Undo all")              # races the 0.5 s poll: either it is still open or already auto-kept
check(a.get("ok") in (True, False), f"answer op replied: {a}")
s = wait_answered(mq, limit=5.0)
check(s.get("state") == "answered" and s.get("answer") == "Keep" and "Kept automatically" in s.get("outcome", ""),
      f"the click did not undo the user's transaction: {s}")
QUERY_M4 = ("import unreal\n"
            "def _q():\n"
            "    eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
            f"    print('PRESENT', any(a.get_actor_label() == '{M4}' for a in eas.get_all_level_actors()))\n"
            "_q()\n")
check(any("PRESENT True" in l for l in transport.send(QUERY_M4)["output"]), "the light spawned after the question is still there")
r = transport.send("import unreal\nprint('UNDO', unreal.AgentBridgeBPLibrary.undo_transaction())\n")
check(any("UNDO True" in l for l in r.get("output", [])), "test light undone again (level clean)")

print("11. presence: a session attaches, its running card is finished by the editor when the connection drops")
import os
sid = f"s-jobtest-{int(time.time())}"
presence = transport.attach(sid)
check(presence is not None, f"attached as {sid}")
pcard = {"id": f"r-jobtest-presence-{int(time.time())}", "session": sid, "title": "Presence test card",
         "label": "bridge/test_jobs.py part 11", "state": "running", "started": time.strftime("%H:%M:%S"),
         "steps": [{"label": "a step that never finishes", "status": "active", "attempt": 1}]}
check(transport.run_update(pcard) is True, "running card tied to the session")
time.sleep(0.5)
presence.close()                                   # what the operating system does when the agent process dies
PROJECT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "UE_Project")
PROJECT_NAME = next(os.path.splitext(f)[0] for f in os.listdir(PROJECT_DIR) if f.endswith(".uproject"))
LOG = os.path.join(PROJECT_DIR, "Saved", "Logs", PROJECT_NAME + ".log")   # the editor log is named after the .uproject
seen = False
t0 = time.time()
while time.time() - t0 < 5 and not seen:
    time.sleep(0.5)
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            seen = f"agent session {sid} disconnected" in f.read()[-200000:]
    except OSError:
        pass
check(seen, f"editor noticed the drop within {time.time() - t0:.1f} s and finished the session's cards (editor log)")

print("13. plugin doors (0.4.1): graph_name on the node doors, override_inherited_component_property")
FOLDER = f"/Game/AgentBridgeJobTest_{int(time.time())}"
PARENT, CHILD = "BP_JobTestParent", "BP_JobTestChild"


def first(prefix, r):
    return next((l[len(prefix):].strip() for l in r.get("output", []) if l.startswith(prefix)), None)


r = transport.send("import unreal, json\n"
                   f"bp = unreal.AgentBridgeBPLibrary.create_blueprint_asset('{FOLDER}', '{PARENT}', 'Actor')\n"
                   "print('BP ' + bp)\n"
                   "guid = unreal.AgentBridgeBPLibrary.add_call_function_node(bp, 'KismetSystemLibrary', 'PrintString', 0, 0, 'UserConstructionScript')\n"
                   "print('GUID ' + guid)\n"
                   "ucs = json.loads(unreal.AgentBridgeBPLibrary.dump_graph(bp, 'UserConstructionScript'))\n"
                   "evg = json.loads(unreal.AgentBridgeBPLibrary.dump_graph(bp, ''))\n"
                   "def guids(g):\n"
                   "    nodes = g.get('nodes', g) if isinstance(g, dict) else g\n"
                   "    return [n.get('guid') for n in nodes]\n"
                   "print('IN_UCS', guid in guids(ucs))\n"
                   "print('IN_EVENTGRAPH', guid in guids(evg))\n"
                   "print('PINS', len(list(unreal.AgentBridgeBPLibrary.list_node_pins(bp, guid, 'UserConstructionScript'))))\n"
                   "print('REMOVED', unreal.AgentBridgeBPLibrary.remove_graph_node(bp, guid, 'UserConstructionScript'))\n")
parent_bp = first("BP ", r)
check(r.get("success") is True and parent_bp and parent_bp.startswith(FOLDER), f"parent Blueprint created: {parent_bp}")
guid = first("GUID ", r)
check(bool(guid), f"call-function node placed in UserConstructionScript: {guid}")
check(first("IN_UCS", r) == "True", "the node is in dump_graph(bp, 'UserConstructionScript')")
check(first("IN_EVENTGRAPH", r) == "False", "and not in dump_graph(bp, '') (the EventGraph)")
check((first("PINS", r) or "0").isdigit() and int(first("PINS", r)) > 0,
      f"list_node_pins finds it with the same graph_name ({first('PINS', r)} pins)")
check(first("REMOVED", r) == "True", "remove_graph_node with the same graph_name removes it")

r = transport.send("import unreal\n"
                   f"bp_path = '{parent_bp}'\n"
                   "sds = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)\n"
                   "bp = unreal.load_asset(bp_path)\n"
                   "root = sds.k2_gather_subobject_data_for_blueprint(bp)[0]\n"
                   "params = unreal.AddNewSubobjectParams(parent_handle=root, new_class=unreal.StaticMeshComponent, blueprint_context=bp)\n"
                   "handle, fail = sds.add_new_subobject(params)\n"
                   "print('ADD_FAIL ' + str(fail))\n"
                   "sds.rename_subobject(handle, 'Mesh')\n"
                   "print('COMPILE_PARENT ' + unreal.AgentBridgeBPLibrary.compile_bp(bp_path))\n"
                   f"child = unreal.AgentBridgeBPLibrary.create_blueprint_asset('{FOLDER}', '{CHILD}', '{PARENT}_C')\n"
                   "print('CHILD ' + child)\n"
                   "print('OVERRIDE [' + unreal.AgentBridgeBPLibrary.override_inherited_component_property(child, 'Mesh', 'StaticMesh', '/Engine/BasicShapes/Cube.Cube') + ']')\n"
                   "print('UNKNOWN [' + unreal.AgentBridgeBPLibrary.override_inherited_component_property(child, 'NoSuchComponent', 'StaticMesh', '/Engine/BasicShapes/Cube.Cube') + ']')\n"
                   "print('COMPILE_CHILD ' + unreal.AgentBridgeBPLibrary.compile_bp(child))\n")
check(r.get("success") is True and first("ADD_FAIL", r) == "", f"StaticMeshComponent 'Mesh' added to the parent: {first('ADD_FAIL', r)!r}")
check((first("COMPILE_PARENT", r) or "").startswith("OK"), f"parent compiles: {first('COMPILE_PARENT', r)!r}")
child_bp = first("CHILD ", r)
check(bool(child_bp), f"child Blueprint created from the parent's generated class: {child_bp}")
check(first("OVERRIDE", r) == "[]", f"override of Mesh.StaticMesh returns '': {first('OVERRIDE', r)!r}")
check((first("UNKNOWN", r) or "").startswith("[unknown component"), f"unknown component name is refused: {first('UNKNOWN', r)!r}")
check((first("COMPILE_CHILD", r) or "").startswith("OK"), f"child compiles with the override: {first('COMPILE_CHILD', r)!r}")
r = transport.send("import unreal\n"
                   f"print('DELETED', unreal.EditorAssetLibrary.delete_directory('{FOLDER}'))\n"
                   f"print('GONE', not unreal.EditorAssetLibrary.does_directory_exist('{FOLDER}'))\n")
check(first("DELETED", r) == "True" and first("GONE", r) == "True", f"test assets removed ({FOLDER})")

print("4b. dismiss_modal: a dialog a script opened is closed on request, the job finishes with nobody clicking")
r = transport.dismiss_modal()
check(r.get("ok") is False and "no modal" in r.get("error", ""), f"refused while no dialog is open: {r}")
DIALOG = ("import unreal\n"
          "unreal.EditorDialog.show_message('AgentBridge job test', 'This box is closed by the dismiss_modal op.', unreal.AppMsgType.OK)\n"
          "print('dialog closed')\n")
sub = transport.submit(DIALOG)
job = sub["job"]
t0 = time.time()
while time.time() - t0 < 10 and not transport.status(job).get("modal"):
    time.sleep(0.2)
s = transport.status(job)
check(s.get("modal") is True, f"the dialog is up: modal={s.get('modal')} title={s.get('modal_title')!r}")
r = transport.dismiss_modal()
check(r.get("ok") is True and r.get("modal_title") == "AgentBridge job test", f"dismiss accepted: {r}")
t0 = time.time()
while time.time() - t0 < 10 and transport.status(job).get("state") != "done":
    time.sleep(0.2)
res = transport.result(job)
check(res.get("success") is True and any("dialog closed" in l for l in res.get("output", [])),
      f"the script finished after the dismissal in {time.time() - t0:.1f} s")
import os as _os
_os.environ[transport.AUTO_DISMISS_ENV] = "1"
t0 = time.time()
r = transport.send(DIALOG, total=60)
del _os.environ[transport.AUTO_DISMISS_ENV]
check(r.get("success") is True and any("dialog closed" in l for l in r.get("output", [])),
      f"send() with {transport.AUTO_DISMISS_ENV}=1 closes the dialog itself and returns the result ({time.time() - t0:.0f} s, after the {transport.MODAL_GRACE:.0f} s grace)")

print("4c. progress window: a slow task with a dialog outlives the modal grace and is waited for, never BLOCKED (findings 2026-09-11, item 1)")
SLOW = ("import unreal, time\n"
        "with unreal.ScopedSlowTask(6, 'AgentBridge slow task test') as task:\n"
        "    task.make_dialog(True)\n"
        "    for i in range(6):\n"
        "        task.enter_progress_frame(1)\n"
        "        time.sleep(2)\n"
        "print('slow task done')\n")
sub = transport.submit(SLOW)
job = sub["job"]
t0 = time.time()
while time.time() - t0 < 10 and not transport.status(job).get("modal"):
    time.sleep(0.2)
s = transport.status(job)
check(s.get("modal") is True and s.get("slow_task") is True,
      f"the progress window is reported as modal AND slow_task: modal={s.get('modal')} slow_task={s.get('slow_task')}")
r = transport.dismiss_modal()
check(r.get("ok") is False and "progress" in r.get("error", ""), f"dismiss_modal refuses to close a progress window: {r}")
while time.time() - t0 < 30 and transport.status(job).get("state") != "done":
    time.sleep(0.5)
res = transport.result(job)
check(res.get("success") is True and any("slow task done" in l for l in res.get("output", [])), "the slow task finished on its own")
t0 = time.time()
r = transport.send(SLOW, total=60)
dt = time.time() - t0
check(r.get("success") is True and not r.get("blocked") and dt > transport.MODAL_GRACE,
      f"send() waited {dt:.0f} s through the progress window (grace {transport.MODAL_GRACE:.0f} s) and returned the result, not BLOCKED")

if len(sys.argv) > 1 and sys.argv[1] == "chat":
    print("12. chat pane: the built-in agent is started by the plugin, answers, lights the session dot, and ends on New chat")
    CHAT_LABEL = "JobTest_ChatLight"

    def chat_state():
        return transport.request({"op": "chat_state"})

    def count_label(label):
        r = transport.send("import unreal\n"
                           "eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
                           f"print('COUNT', sum(1 for a in eas.get_all_level_actors() if a.get_actor_label() == '{label}'))\n")
        for line in r.get("output", []):
            if line.startswith("COUNT "):
                return int(line.split()[1])
        return -1

    st = chat_state()
    check(st.get("builtin") is True, f"agent mode is Built-in (the op is refused otherwise): {st}")
    check(st.get("live") is False, "no session before the first message")
    print(f"       model: {st.get('model')}")
    sent = transport.request({"op": "chat", "text": f"Spawn one point light at (0, 0, 900) and label it {CHAT_LABEL}. Then finish."})
    check(sent.get("accepted") is True, f"message accepted like a click on Send: {sent}")
    t0 = time.time()
    max_presence, reply = 0, None
    while time.time() - t0 < 300:
        time.sleep(1.0)
        st = chat_state()
        max_presence = max(max_presence, int(st.get("presence", 0)))
        replies = [l for l in st.get("transcript", []) if l.startswith("agent: ") or l.startswith("error: ")]
        if replies and not st.get("pending"):
            reply = replies[-1]
            break
        if not st.get("live") and time.time() - t0 > 5:
            break
    print(f"       {time.time() - t0:.0f} s, transcript:")
    for l in st.get("transcript", []):
        print("         " + l[:160].replace(chr(10), " "))
    check(st.get("live") is True, "the agent process is running (spawned by the first message)")
    check(reply is not None and reply.startswith("agent: "), f"a reply came back through the pipe: {str(reply)[:80]}")
    check(max_presence >= 1, f"the session dot was on while the agent worked (presence seen: {max_presence})")
    check(count_label(CHAT_LABEL) == 1, "the light the agent was asked for exists in the level")
    ended = transport.request({"op": "chat", "new": True})
    check(ended.get("accepted") is True, "New chat accepted")
    t0 = time.time()
    while time.time() - t0 < 10:
        st = chat_state()
        if not st.get("live") and int(st.get("presence", 0)) == 0:
            break
        time.sleep(0.25)
    check(st.get("live") is False, f"the process exited after New chat (in {time.time() - t0:.1f} s, before the 5 s terminate)")
    check(int(st.get("presence", 0)) == 0, "the session dot is off again")
    check(any(l == "system: Session ended" for l in st.get("transcript", [])), f"transcript after New chat: {st.get('transcript')}")
    r = transport.send("import unreal\n"
                       "eas = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
                       f"for a in [x for x in eas.get_all_level_actors() if x.get_actor_label() == '{CHAT_LABEL}']:\n"
                       "    eas.destroy_actor(a)\n"
                       "print('cleaned')\n")
    check(r.get("success") is True and count_label(CHAT_LABEL) == 0, "test light removed (level clean)")

if len(sys.argv) > 1 and sys.argv[1] == "decide":
    print("6. decision in the Monitor: click Undo or Keep in the Agent Bridge Monitor window")
    t0 = time.time()
    chosen = transport.ask("Test decision from bridge/test_jobs.py: click either button.", ["Undo", "Keep"])
    check(chosen in ("Undo", "Keep"), f"the click came back as {chosen!r} after {time.time() - t0:.0f} s")

if len(sys.argv) > 1 and sys.argv[1] == "modal":
    print("4. modal dialog: watch the editor and click OK when it appears")
    script = ("import unreal\n"
              "unreal.EditorDialog.show_message('AgentBridge job test', 'Click OK to let the job finish.', unreal.AppMsgType.OK)\n"
              "print('dialog closed')\n")
    t0 = time.time()
    r = transport.send(script, total=120)
    dt = time.time() - t0
    check(r.get("blocked") is True, f"send() returned BLOCKED in {dt:.1f} s (grace {transport.MODAL_GRACE:.0f} s, not a 35 s timeout)")
    check("AgentBridge job test" in r.get("error", ""), "the dialog title is in the error text")
    job = r.get("job")
    print("       waiting for someone to click OK in the editor ...")
    while transport.status(job)["state"] != "done":
        time.sleep(0.5)
    res = transport.result(job)
    check(res.get("success") is True and any("dialog closed" in l for l in res.get("output", [])),
          "result available after the dialog was closed")

print("\nRESULT:", "ALL OK" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(0 if not failures else 1)
