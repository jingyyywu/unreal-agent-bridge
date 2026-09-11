"""
MCP server for the Unreal Agent Bridge.

Wraps the TCP bridge (AgentBridge plugin, 127.0.0.1:55557) as MCP tools, so any
MCP-capable client -- Claude desktop app (chat or Cowork mode), Claude Code,
or other agents -- can drive a running Unreal editor.

Registration (Claude desktop app): Settings -> Developer -> Edit Config, add:

    {
      "mcpServers": {
        "unreal-bridge": {
          "command": "python",
          "args": ["<repo>\\\\bridge\\\\mcp_server.py"]
        }
      }
    }

Requires: pip install "mcp[cli]"

Boundary (D2, 2026-09-10). Level actors and new assets are undoable and
always allowed; opening or creating a level is allowed after the agent has
told the user which level and why (the editor's own dialog covers unsaved
changes and the job protocol reports it as modal); saving is the user's own
action, except `agent_bridge_assets.save_new(asset)` for assets the agent
created in this run (it saves only what is not yet on disk); deleting,
renaming or moving assets, console commands and the undo history itself stay
the user's. The tool descriptions below carry the same text for the model.

Screenshot (D7). unreal_screenshot asks the editor for a high-resolution
screenshot into <Project>/Saved/AgentBridge/screenshot-<stamp>.png through an
internal script (no run card row is touched), polls for the file (the capture
happens on a later frame) and returns it as an image.

Presence. This process is one agent session (SESSION_ID, "s-mcp-..."), like a
run.py session: the editor's Monitor shows the session dot green while an
attach connection is open and ties this session's run cards to it, so a
card cannot stay running forever when this process dies. The connection is
opened lazily by _ensure_presence() at the top of every tool that talks to
the editor (the editor may not be running when the MCP server starts), checked for a
peer close on every call (this process outlives many editor sessions: after
an editor restart the next call attaches to the new editor), and dropped
when a tool reports an unreachable editor so the next call attaches again.
At exit a run left open is finished with reason "session".
"""
import atexit
import glob
import json
import os
import select
import socket
import threading
import time

from mcp.server.fastmcp import FastMCP, Image

import executor
import transport
from transport import send as _send

SESSION_ID = f"s-mcp-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
EXECUTOR = executor.Executor(audit_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "agent_loop", "logs", "audit.jsonl"))
EXECUTOR.session = SESSION_ID
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCREENSHOT_WAIT = 10.0      # seconds to wait for the capture file: the editor writes it on a later frame
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

_presence = None    # the attach socket; None = not attached yet, the last attach failed, or the editor went away

mcp = FastMCP("unreal-bridge")


def _presence_alive():
    """True while the attach socket is open and its peer has not closed it.
    A socket whose peer is gone keeps a valid fileno, so the descriptor alone
    says nothing: the editor never writes on the attach connection after the
    ok line, so 'readable' means EOF or reset, i.e. the editor went away."""
    if _presence is None or _presence.fileno() < 0:
        return False
    try:
        readable, _, _ = select.select([_presence], [], [], 0)
        if not readable:
            return True                                    # quiet, still connected
        return bool(_presence.recv(1, socket.MSG_PEEK))    # b"" = closed by the editor
    except OSError:
        return False


def _ensure_presence():
    """Open the presence connection if there is none, or if the editor that
    accepted the last one is gone (restarted). Never raises: without an
    editor the tools still answer (with their own 'cannot reach' errors) and
    the next call tries again."""
    global _presence
    if _presence_alive():
        return
    _drop_presence()
    try:
        _presence = transport.attach(SESSION_ID, timeout=5.0)
        _start_warm_up()                 # the editor is there: the catalog can be located and indexed
    except Exception:
        _presence = None


def _drop_presence():
    """The editor could not be reached: forget the socket so the next tool call
    attaches again (the old one, if any, is closed by the editor's exit anyway)."""
    global _presence
    if _presence is not None:
        try:
            _presence.close()
        except Exception:
            pass
    _presence = None


def _finish_open_run():
    """At exit: a run left open (no unreal_end_run) gets its card finished."""
    try:
        EXECUTOR.end_run("session")    # None when no run is open
    except Exception:
        pass


atexit.register(_finish_open_run)


_warm_started = False


def _warm_retrieval():
    """Build the retrieval indexes in the background, so the first
    unreal_find_function of a session answers in seconds instead of timing out
    on the client side (2026-09-11). The catalog is the project's, so this
    needs the editor: started once the presence has attached (see
    _ensure_presence), not at process start. A failure is not an error here:
    the tool reports it when called."""
    try:
        import retrieval
        retrieval.warm_up()
    except Exception:
        pass


def _start_warm_up():
    global _warm_started
    if not _warm_started:
        _warm_started = True
        threading.Thread(target=_warm_retrieval, name="retrieval-warm-up", daemon=True).start()


@mcp.tool()
def unreal_ping() -> str:
    """Check that the Unreal editor is running and the AgentBridge plugin is
    listening. Returns 'pong' on success."""
    _ensure_presence()
    try:
        resp = _send("print('pong')", timeout=5.0)
        return "pong" if resp.get("success") else f"bridge error: {resp.get('error')}"
    except OSError as e:
        _drop_presence()
        return (f"cannot reach Unreal ({e}). Is the editor open with the "
                "AgentBridge plugin enabled?")


@mcp.tool()
def unreal_exec(script: str, op_id: str = "", confirm: bool = False, step: int = 0, steps: list[int] | None = None) -> str:
    """Execute Python code inside the running Unreal editor (editor context,
    `import unreal` available; runs on the game thread).

    IMPORTANT for agents: before writing code, read skills/SKILL.md in the repo
    for the workflow (decompose -> match recipes -> improvise -> harvest), the
    conventions, and how to look up APIs in the project's catalog
    (<Project>/Saved/AgentBridge/catalog, unreal_find_function searches it). Our own
    Blueprint-authoring functions live in unreal.AgentBridgeBPLibrary.

    Safety layer (bridge/executor.py): the script is classified as
    query / mutate / destructive (rules in bridge/tiers.json). Mutate scripts
    are NOT rolled back on failure: what ran before the error stays in the
    level and the result's note names the actors already created; continue on
    them with a new op_id instead of re-running the script. Destructive means
    beyond undo (saving, deleting/renaming/moving assets, console and undo
    commands): those are the USER's own actions and the executor rejects them
    (a rejection says so in `error`); do the undoable part, then stop and
    tell the user exactly what to do in the editor. Spawning, editing or
    destroying level actors and creating or editing your own new assets are
    undoable and always allowed. Opening an existing level or creating a new
    one is allowed too, but say which level and why BEFORE the script that
    switches (the editor's own dialog covers unsaved changes and shows up as
    "blocked"). Saving is the user's, with one exception: an asset YOU created
    in this run may be saved with `agent_bridge_assets.save_new(asset)`
    (`finalize()` for materials routes through it); it saves only an asset
    whose package is not yet on disk and refuses otherwise, so it can never
    overwrite the user's work.
    (AGENTBRIDGE_CONFIRM=auto turns the gate off for trusted scripts only.)
    An op_id that succeeded, or that already created actors, is never
    executed again; reuse an op_id only when the note says the script failed
    before creating anything. A script that failed part-way leaves its actors
    in place: continue on them under a new op_id and finish the remaining
    steps; stop only when they cannot proceed without the failed one. Nobody
    is asked mid-task; the user reviews once at the end (unreal_end_run).
    DeprecationWarning lines are informational and are returned under
    `warnings`, never a failure.

    Long scripts are simply waited for (up to 300 s). If the editor shows a
    modal dialog for more than a few seconds, the result comes back with
    "blocked": true and the dialog's title in `error`: the script is still
    running and finishes when the dialog is closed, so do NOT resend it; tell
    the user to close the dialog.

    Wrap a task in unreal_begin_run / unreal_end_run so the user gets the
    run's card in the editor, declare the steps with unreal_set_plan before
    the first script, and pass `step` (1-based plan step) on every call so
    the card's rows follow the work; `steps` (a list) when one script covers
    several plan steps. Only listed steps are marked.

    Returns a JSON string: {"success", "output", "error", "tier", "op_id", "note"}.
    """
    _ensure_presence()
    try:
        result = EXECUTOR.run(script, op_id=op_id or None, confirm=confirm, step=steps or step or None)
    except Exception as e:   # refused question, protocol error, audit write: one JSON shape for the model
        if isinstance(e, OSError):
            _drop_presence()     # only a connectivity error means the editor is gone; a closed presence while
                                 # the editor is alive would finish the open run's card as "disconnected"
        return json.dumps({"success": False, "output": [],
                           "error": f"cannot reach Unreal: {e}"})
    if not result.get("success") and str(result.get("error", "")).startswith("cannot reach the editor"):
        _drop_presence()     # the executor's own unreachable-editor result: attach again on the next call
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
def unreal_begin_run(label: str = "") -> str:
    """Call once when starting a task that will send scripts to the editor
    (label = the task in the user's words). Forgets earlier op_ids and records
    the undo depth and the asset list, so unreal_end_run can tell the user what
    was built and how many Ctrl+Z presses undo it."""
    _ensure_presence()
    EXECUTOR.begin_run(label)
    return "run started"


@mcp.tool()
def unreal_set_plan(title: str, steps: list[str]) -> str:
    """Declare or update the plan: the rows of the run's card in the editor.
    Call it BEFORE the first script and AGAIN whenever the plan changes.
    Title: 3 to 6 words in the user's terms. Steps: 1 to 7 outcomes the user
    cares about, in order, one short sentence each. Steps are identified by
    their label: a step that already ran keeps its result under the same
    label, a new label is a new step, a step that ran is never removed by a
    re-plan, and a step you will not do is simply left out. Tag every script
    with `step`; an untagged script runs but updates no row."""
    _ensure_presence()
    return EXECUTOR.set_plan(title, steps)


@mcp.tool()
def unreal_wait_user(question: str) -> str:
    """You need the user's answer to go on: the run's card in the Monitor says so
    (state waiting) and stays open. Ask the question in your reply; when the
    user answers and you send the next script, the run resumes by itself."""
    _ensure_presence()
    return "waiting" if EXECUTOR.wait_for_user(question) else "no run is open (call unreal_begin_run first)"


@mcp.tool()
def unreal_end_run() -> str:
    """Call once when the task is finished. If steps are still failed, not
    started, or handed to the user without unreal_wait_user, the FIRST call
    returns that list and the run stays open, so you can retry, ask, or call
    it again; the second call is accepted as it is. Posts a "Run
    finished" banner in the editor's Agent Bridge Monitor (scripts ok / failed
    / handed over, created actors, new assets, the Ctrl+Z count) with Keep /
    Undo all buttons when there is something to undo; the editor itself undoes
    the whole run if the user clicks Undo all. Returns the same summary as
    JSON; repeat the Ctrl+Z sentence to the user in your final message."""
    _ensure_presence()
    problem = EXECUTOR.finish_check()
    if problem:
        return "REJECTED, the job is not finished: " + problem
    s = EXECUTOR.end_run()
    return json.dumps(s, ensure_ascii=False) if s else "no run is open (call unreal_begin_run first)"


def _screenshot_script(width, height):
    """The editor computes the file path itself (its Saved dir) and prints it
    as 'FILE <path>' with forward slashes: the engine keeps a filename as
    given only when it contains a '/', otherwise it moves it under its own
    screenshot folder. Internal: the Monitor keeps it out of the activity
    log and no run card row is touched."""
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    return (executor.INTERNAL +
            "import unreal, os\n"
            "_d = os.path.join(unreal.Paths.project_saved_dir(), 'AgentBridge')\n"
            "os.makedirs(_d, exist_ok=True)\n"
            f"_p = os.path.abspath(os.path.join(_d, 'screenshot-{stamp}.png')).replace(chr(92), '/')\n"
            f"unreal.AutomationLibrary.take_high_res_screenshot({int(width)}, {int(height)}, _p)\n"
            "print('FILE ' + _p)\n")


def _wait_for_file(path, wait):
    """Poll for the capture: the exact file, or one the engine derived from
    it by adding a suffix (same stem, same request). Returns the PNG bytes
    or None after `wait` seconds. A file that exists but is not a complete
    PNG yet is polled again."""
    stem = path[:-4] if path.lower().endswith(".png") else path
    deadline = time.time() + wait
    while True:
        for candidate in [path] + sorted(glob.glob(glob.escape(stem) + "*.png")):
            try:
                with open(candidate, "rb") as f:
                    data = f.read()
            except OSError:
                continue
            if data.startswith(PNG_SIGNATURE) and data.endswith(b"IEND\xaeB`\x82"):
                return data
        if time.time() >= deadline:
            return None
        time.sleep(0.25)


def take_screenshot(width=1280, height=720, wait=None):
    """unreal_screenshot's body with the wait as a parameter (tests use a short
    one). Returns an Image or an error string."""
    wait = SCREENSHOT_WAIT if wait is None else wait
    _ensure_presence()
    try:
        resp = _send(_screenshot_script(width, height), timeout=35.0)
    except OSError as e:
        _drop_presence()
        return f"cannot reach Unreal ({e}). Is the editor open with the AgentBridge plugin enabled?"
    if not resp.get("success"):
        return f"screenshot not requested: {resp.get('error')}"
    lines = [str(x) for x in (resp.get("output") or [])]
    files = [x[5:].strip() for x in lines if x.startswith("FILE ")]
    if not files:
        return "screenshot not requested: the editor did not report a file path. Output: " + " | ".join(lines)[:500]
    data = _wait_for_file(files[0], wait)
    if data is None:
        return (f"no screenshot appeared at {files[0]} within {wait:.0f} s. The capture happens on a later editor "
                "frame: the editor may be idle in the background, showing a modal dialog, or without a viewport. "
                "Bring the editor window to the front and call again.")
    return Image(data=data, format="png")


@mcp.tool(structured_output=False)
def unreal_screenshot(width: int = 1280, height: int = 720) -> Image | str:
    """Take a high-resolution screenshot of the editor's active viewport and
    return it as an image (PNG), so you can SEE what you built instead of
    inferring it from counts and bounds: an empty or black scene (camera
    pointing away, light pointing up, wrong Rotator argument order) shows
    here and nowhere else. The file is written to
    <Project>/Saved/AgentBridge/screenshot-<stamp>.png; the capture happens on
    a later editor frame, so the call waits up to 10 s for it. No run card
    row is touched. Returns an error string when the editor cannot be reached
    or no file appears (editor idle in the background, a modal dialog open)."""
    return take_screenshot(width, height)


@mcp.tool()
def unreal_find_function(query: str, k: int = 10) -> str:
    """Search the engine function catalog by intent, in plain words
    (e.g. "set light intensity", "spawn an actor at a location").
    Returns the top-k methods as "Class.method | typed signature".
    Call this before browsing the catalog by class name. BM25 by default;
    hybrid BM25 + embeddings when the environment has AGENTBRIDGE_EMBED=1.
    """
    import retrieval
    try:
        return retrieval.find_functions(query, k=k)
    except Exception as e:
        return f"retrieval unavailable: {e}"


@mcp.tool()
def unreal_skill_docs() -> str:
    """Return the skill library entry point (skills/SKILL.md) plus the recipe
    index (skills/recipes/INDEX.md). Call this FIRST in a new session before
    doing any Unreal work."""
    out = []
    for rel in ("skills/MODE.md", "skills/SKILL.md", "skills/recipes/INDEX.md"):
        path = os.path.join(REPO_ROOT, rel)
        try:
            with open(path, encoding="utf-8") as f:
                out.append(f"===== {rel} =====\n{f.read()}")
        except OSError as e:
            out.append(f"===== {rel} ===== (unreadable: {e})")

    # Overlay skill packs: the conventional in-repo location (gitignored)
    # is always checked; extra locations can be listed one-per-line in
    # bridge/extra_skill_dirs.local.txt (also gitignored).
    overlay_dirs = [os.path.join(REPO_ROOT, "skills", "overlay")]
    cfg = os.path.join(REPO_ROOT, "bridge", "extra_skill_dirs.local.txt")
    if os.path.exists(cfg):
        with open(cfg, encoding="utf-8") as f:
            overlay_dirs += [l.strip() for l in f if l.strip() and not l.startswith("#")]
    for d in overlay_dirs:
        for fname in ("INDEX.md", "SKILL.md", "recipes/INDEX.md"):
            p = os.path.join(d, fname)
            if os.path.exists(p):
                with open(p, encoding="utf-8") as f:
                    out.append(f"===== OVERLAY {d}/{fname} =====\n{f.read()}")
    return "\n\n".join(out)


if __name__ == "__main__":
    mcp.run()
