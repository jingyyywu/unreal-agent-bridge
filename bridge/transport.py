"""
transport.py -- the one place that knows how to reach the AgentBridge plugin.

send(script) -> dict  {"success": bool, "output": [lines], "error": str, "job": "j-0007"}
Both runtimes (mcp_server.py for Claude Code, agent_loop for the hand-written
loop) and the eval referee go through here, so the executor can sit in front
of it for both.

Job protocol (plugin v0.3, 2026-09-08). A script is a job:
`submit` returns an id at once, the plugin's game thread runs one job per
frame, and this client polls `status`, which the plugin answers off the game
thread. So a slow script is simply waited for (up to `total` seconds), and a
modal dialog, which Slate reports even while the game thread is stuck inside
the script, comes back within a poll as a clear error instead of a silent
35 s timeout. The job keeps running; `result(job)` fetches it once the user
closes the dialog. Old plugins without the protocol answer a submit
synchronously with the classic result, and send() returns that unchanged.
"""
import json
import os
import select
import socket
import sys
import time

HOST, PORT = "127.0.0.1", 55557
TOTAL_WAIT = 300.0        # seconds a single send() waits for a job before giving up
FIRST_POLL = 0.03         # polling starts fast (most referee scripts finish in milliseconds)
MAX_POLL = 0.5            # and settles here
MODAL_GRACE = 8.0         # a modal window must persist this long before send() gives up on the job:
                          # progress windows (saving, loading, editor start-up) are modal too and go away
                          # by themselves; a dialog that needs a click does not (seen 2026-09-08: a
                          # transient start-up modal made the first job come back as BLOCKED in 24 ms)


def request(obj, timeout=35.0):
    """One JSON line in, one JSON line out. `timeout` is the socket wait for
    the answer; the plugin answers job ops in milliseconds off the game thread."""
    with socket.create_connection((HOST, PORT), timeout=timeout) as s:
        s.sendall((json.dumps(obj) + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf.decode("utf-8"))


def submit(script, timeout=35.0):
    return request({"op": "submit", "script": script}, timeout)


def status(job, timeout=35.0):
    return request({"op": "status", "job": job}, timeout)


def result(job, timeout=35.0):
    r = request({"op": "result", "job": job}, timeout)
    r.setdefault("job", job)
    return r


def attach(session_id, timeout=35.0):
    """Open the agent's presence connection and return the socket: keep it for
    the life of the session (never read or write it again). When this process
    ends, for any reason, the operating system closes it and the editor
    finishes every running or waiting card of `session_id` at once."""
    s = socket.create_connection((HOST, PORT), timeout=timeout)
    s.sendall((json.dumps({"op": "attach", "session": session_id}) + "\n").encode("utf-8"))
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = s.recv(65536)
        if not chunk:
            break
        buf += chunk
    r = json.loads(buf.decode("utf-8") or "{}")
    if not r.get("ok"):
        s.close()
        raise RuntimeError("the bridge refused the attach: " + str(r.get("error", r)))
    s.settimeout(None)
    return s


def presence_alive(sock):
    """True while an attach socket is open and its peer has not closed it.
    A socket whose peer is gone keeps a valid fileno, so the descriptor alone
    says nothing: the editor never writes on the attach connection after the
    ok line, so 'readable' means EOF or reset, i.e. the editor went away
    (restarted). Same definition as the MCP server's presence check."""
    if sock is None or sock.fileno() < 0:
        return False
    try:
        readable, _, _ = select.select([sock], [], [], 0)
        if not readable:
            return True                                 # quiet, still connected
        return bool(sock.recv(1, socket.MSG_PEEK))      # b"" = closed by the editor
    except OSError:
        return False


def run_update(run, timeout=35.0):
    """Upsert one run card in the Monitor's history (newest on top):
    {"id", "title", "label", "state": running|finished, "duration_s",
    "started", "steps": [{"label", "status", "attempt"}], "summary"}."""
    r = request({"op": "run", "run": run}, timeout)
    if not r.get("ok"):
        raise RuntimeError("the bridge refused the run update: " + str(r.get("error", r)))
    return True


def post(text, options, title=None, undo_to=None, run=None, timeout=35.0):
    """Put a banner with one button per option in the editor's Monitor window
    and return its question id at once; nobody has to wait for the click.
    `title` is the header. `undo_to` (a transaction id from the marker door,
    "" for an empty stack) makes an answer that starts with "Undo" undo every
    transaction above that marker, executed by the plugin itself on the
    click, so it works after the agent process has exited. `run` (a run id)
    puts the buttons inside that run's card instead of the top banner."""
    req = {"op": "ask", "question": text, "options": list(options)}
    if title:
        req["title"] = title
    if undo_to is not None:
        req["undo_to"] = undo_to
    if run:
        req["run"] = run
    r = request(req, timeout)
    if not r.get("accepted"):
        raise RuntimeError("the bridge refused the question: " + str(r.get("error", r)))
    return r["question"]


def notice(text, title="Run finished", timeout=35.0):
    """A banner with a single Dismiss button (a summary with nothing to undo)."""
    return post(text, ["Dismiss"], title, None, timeout)


def ask(question, options=("Yes", "No"), title=None, timeout=35.0, poll=0.5):
    """post() and wait for the click. No total timeout by decision
    (2026-09-08): the user answers when they look at the editor. Returns the chosen
    option text."""
    qid = post(question, options, title, None, timeout)
    while True:
        s = request({"op": "status", "job": qid}, timeout)
        state = s.get("state")
        if state == "answered":
            return s.get("answer", "")
        if state == "unknown":
            raise RuntimeError(f"the bridge does not know question {qid} any more (editor restarted?)")
        time.sleep(poll)


def answer(question_id, option, timeout=35.0):
    """Answer a pending question without the Monitor (tests and automation only)."""
    return request({"op": "answer", "question": question_id, "answer": option}, timeout)


AUTO_DISMISS_ENV = "AGENTBRIDGE_AUTO_DISMISS"   # "1": send() closes a modal window instead of returning BLOCKED (the eval)
MAX_AUTO_DISMISS = 3                            # per job: a dialog that reopens at once is reported, not fought


def dismiss_modal(timeout=35.0):
    """Ask the editor to close the active modal window on its next Slate tick
    (a message box closes with its default answer, a save prompt cancels).
    For unattended runs only: nobody is at the editor to click, and a
    dialog a script opened would otherwise block every later job
    (2026-09-10: a Blueprint factory's "Cannot create a blueprint" box
    stopped a whole eval batch). Returns the plugin's reply
    ({"ok": true, "modal_title": ...} or {"ok": false, "error": ...})."""
    return request({"op": "dismiss_modal"}, timeout)


def send(script, timeout=35.0, total=TOTAL_WAIT):
    """Run a script and wait for its result (see the module docstring)."""
    r = submit(script, timeout)
    if "accepted" not in r:                 # old plugin: executed synchronously, classic reply
        return r
    if not r.get("accepted"):
        return {"success": False, "output": [], "error": r.get("error", "submit refused")}
    job = r["job"]
    t0 = time.time()
    delay = FIRST_POLL
    modal_since = None
    dismissed = 0
    auto_dismiss = os.environ.get(AUTO_DISMISS_ENV) == "1"
    while True:
        s = status(job, timeout)
        state = s.get("state")
        now = time.time()
        if state == "done":
            return result(job, timeout)
        if state == "unknown":
            raise RuntimeError(f"the bridge does not know job {job} any more (editor restarted?)")
        # A progress window (an import, a cook, a save: `slow_task` from the plugin's GIsSlowTask)
        # is modal too, but it needs no click and closes by itself: the job is simply waited for,
        # bounded by `total`. Only a modal window that is not a slow task counts toward the grace.
        # (2026-09-11: a 55 MB FBX import outlived the 8 s grace and was reported as BLOCKED;
        # the agent then asked the user to close a dialog that did not exist.)
        if s.get("modal") and not s.get("slow_task"):
            modal_since = modal_since or now
            if now - modal_since >= MODAL_GRACE:
                title = s.get("modal_title") or "?"
                if auto_dismiss and dismissed < MAX_AUTO_DISMISS and dismiss_modal(timeout).get("ok"):
                    # Unattended: close the dialog and keep waiting for the job; the result
                    # carries the script's own outcome, and the editor log names the window.
                    dismissed += 1
                    modal_since = None
                    print(f"[transport] modal window '{title}' dismissed (unattended run, job {job})", file=sys.stderr)
                    time.sleep(MAX_POLL)
                    continue
                return {"success": False, "output": [], "job": job, "blocked": True,
                        "error": (f"BLOCKED: the editor has been showing a modal window '{title}' for "
                                  f"{now - modal_since:.0f} s while job {job} is {state}. Nothing is lost: the "
                                  f"script keeps running and finishes when the dialog is closed. Do NOT change the "
                                  f"script or the op_id. Ask the user to close the dialog (ask_user; MCP: "
                                  f"unreal_wait_user), then resend the SAME op_id: you get the job's real result and "
                                  f"the script is not run again.")}
        else:
            modal_since = None
        if now - t0 > total:
            busy = " behind a progress window" if s.get("slow_task") else ""
            return {"success": False, "output": [], "job": job, "timed_out": True,
                    "error": (f"TIMEOUT: job {job} is still {state}{busy} after {total:.0f} s "
                              f"(game thread last ticked {s.get('game_thread_stalled_s', 0):.0f} s ago). "
                              f"The script may still finish. Do NOT change the script or the op_id. Check the editor "
                              f"(ask the user if a dialog is up: ask_user; MCP: unreal_wait_user), then resend the SAME "
                              f"op_id: once the job has finished you get its real result and the script is not run again.")}
        time.sleep(delay)
        delay = min(delay * 2, MAX_POLL)
