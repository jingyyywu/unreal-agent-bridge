"""
executor.py -- tool execution safety layer (sprint project B).

Sits between any agent runtime and transport.send(). Every unreal_exec script
passes through Executor.run(), which applies, in order:

  1. classify   -> query | mutate | destructive   (rules in tiers.json)
  2. dedupe     -> same op_id twice returns the first result, no re-execution;
                   an op_id whose script failed AFTER creating actors is also
                   never re-executed (re-running it would create them again),
                   the model gets the created-actor names once more instead
  3. gate       -> destructive (beyond undo: saves, asset delete/rename/move,
                   console and undo commands) is the USER's action, never the
                   agent's (decision 2026-09-08; levels reopened 2026-09-10, D2:
                   loading or creating a level is mutate, announced to the user
                   first, the editor's own dialog covers unsaved changes). Mode,
                   set once per session (AGENTBRIDGE_CONFIRM or confirm_mode) and
                   mirrored into the tool text the model reads (confirm_text):
                     deny  (default: interactive use and the eval) rejects every
                           destructive script; the agent hands the step to the user
                     auto  (trusted scripts only) runs destructive scripts unasked
                   There is no confirm flag and no confirmation dialog.
  4. isolate    -> every agent script goes to the editor wrapped (isolate()):
                   the editor compiles the ORIGINAL source under its own file
                   name and runs it in a fresh namespace that is cleared and
                   garbage-collected afterwards, so script-level names (a held
                   World, an actor list) never survive into the next script
                   (D1, 2026-09-10: the "World Memory Leaks" crash on a level
                   switch came from exactly such a name). Module imports persist.
                   Tracebacks keep the agent's line numbers. Classification,
                   dedupe and the audit look at the original script; only the
                   wire text is wrapped. Internal bookkeeping scripts (INTERNAL
                   prefix) are sent as they are.
  5. execute    -> no undo folding, no automatic rollback (decision,
                   2026-09-08): every write stays its own undo entry so the
                   user can Ctrl+Z part of an agent's work. A failed mutate
                   script may leave partial changes. The executor snapshots
                   the level's actors before and after the script; on failure
                   the result's `note` NAMES the actors created before the
                   error so the model continues on them instead of re-running
                   the whole script (eval 2026-09-08: blind re-runs were the
                   dominant failure, duplicate actors). Nobody is asked in the
                   middle of a job (decision 2026-09-09: people start the agent
                   and walk away; a question that waits mid-way kills a job that
                   could have finished). The note tells the model to continue on
                   the remaining steps, and to stop and report only when the
                   remaining steps depend on the failed one. A mid-run Undo /
                   Keep question existed for one evening (2026-09-08) and was
                   removed the next day.
  6. Runs      -- begin_run(label) at the start of one user instruction, end_run()
                   at its end. The executor records the asset list at the start
                   and the top transaction (the run's marker) when the run's
                   first script goes to the editor (the moment the card appears,
                   so a click on the previous job's Undo all in between is not
                   counted against this run), counts scripts
                   (ok / failed / failed part-way / handed to the user / still
                   running behind a dialog) and the actors each mutate script
                   created or removed, notices when the undo stack moved between
                   two agent scripts (the user's own edits or selections), and at
                   the end posts a "Run finished" notice in the Monitor: what was
                   built, new assets, and how many Ctrl+Z presses return the level
                   to before the run (counted exactly above the marker by the
                   CountTransactionsAbove door; "cannot say" when the undo history
                   was reset or trimmed). When there is something to undo and a
                   user exists (AGENTBRIDGE_ASK_ON_END != "0"; the eval sets "0"),
                   the notice carries two buttons, Keep / Undo all, and the plugin
                   itself undoes the whole run on the click (it holds the marker),
                   so the click works after this process has exited. This is the
                   user's ONE review point (decision 2026-09-09): the agent works
                   through, the user looks once. Helper scripts start with
                   INTERNAL so the plugin keeps them out of the Monitor.
  7. audit      -> one JSON line per call in logs/audit.jsonl
  8. plan       -> set_plan(title, steps) gives the run its card rows; the `step`
                   tag on a script says which row(s) it works on; the executor
                   derives every row's status from what actually ran (not
                   started, in progress, finished, failed, waiting for the user,
                   interrupted) and the model supplies only the words. finish is
                   the model's decision: finish_check() returns the rows that
                   are not settled ONCE per run, so the model can retry, ask or
                   confirm; a second finish is accepted as it is and the card
                   shows the rows as they are.

                   History, kept because it is the lesson of this project. The
                   plan was a CONTRACT from 2026-09-09 to 2026-09-10: every step
                   carried an expected op (todo or skip), a script without a
                   tag, outside the plan or on a skip step was refused before it
                   ran, and finish was refused as often as the contract was not
                   met. It was built after a weak model (gpt-4.1-mini) marked
                   dropped steps finished, sent placeholder scripts and ended
                   jobs with text. Measured on 2026-09-10 with the corrected
                   harness eval: Sonnet 5 15/15 with the contract invisible in
                   its traces, but the same contract turned mini's finished
                   work into open jobs: it read "skip" as "done", marked
                   succeeded steps skip, had finish refused, toggled the ops
                   back and forth and was stopped by the repeat detector twelve
                   turns after the level was already right; in another row a
                   whole script was refused for one save call and the model
                   reported a light it never spawned (caught by the level
                   check, not by the contract). A capable model (Fable through
                   the MCP server) lost two scripts to tag refusals. So the
                   vocabulary the contract added (todo/skip, refusals) cost
                   turns on every model and protected nothing the level check
                   and the op_id dedupe did not already protect. The rows stay
                   (truth from execution); the refusals went, except the one
                   diff on finish, which the capable models used well.

State (seen ops, audit) lives on the Executor instance: one per session.
"""
import json
import os
import time

import transport

_HERE = os.path.dirname(os.path.abspath(__file__))
_TIERS_PATH = os.path.join(_HERE, "tiers.json")



INTERNAL = "# agentbridge:internal\n"     # the plugin keeps scripts with this first line out of the Monitor
SNAPSHOT_ACTORS = (
    INTERNAL +
    "import unreal, json\n"
    "def _snapshot():\n"
    "    s = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
    "    print('ACTORS ' + json.dumps([[a.get_name(), a.get_actor_label()] for a in s.get_all_level_actors()]))\n"
    "_snapshot()\n"
)   # name = identity (unique), label = what the user sees in the Outliner

ISOLATED = "# agentbridge:isolated\n"     # first line of a wrapped agent script (see isolate)
_ISOLATED_SRC = "_agentbridge_src = "     # the wrapper line that carries the original source, as a repr


def isolate(script):
    """The text that goes to the editor for an agent script (D1, 2026-09-10).
    The editor runs every job in its shared __main__ namespace, so a script-
    level name (`w = get_editor_world()`) outlives its script and a later level
    switch crashes the editor ("World Memory Leaks"). The wrapper compiles the
    ORIGINAL source under its own file name (line numbers in tracebacks are
    the agent's) and runs it in a fresh dictionary that is cleared, deleted
    and garbage-collected afterwards. Module imports survive (they live in
    sys.modules), script-level names do not. Internal bookkeeping scripts
    are returned unchanged. The fresh namespace still says __name__ ==
    "__main__": before D1 every script ran in the plugin's __main__, and an
    agent script with an `if __name__ == "__main__":` guard keeps running."""
    if script.startswith(INTERNAL):
        return script
    return (ISOLATED +
            "import gc as _agentbridge_gc\n" +
            _ISOLATED_SRC + repr(script) + "\n"
            "_agentbridge_ns = {\"__name__\": \"__main__\"}\n"
            "try:\n"
            "    exec(compile(_agentbridge_src, \"<agent script>\", \"exec\"), _agentbridge_ns)\n"
            "finally:\n"
            "    _agentbridge_ns.clear()\n"
            "    del _agentbridge_ns, _agentbridge_src\n"
            "    _agentbridge_gc.collect()\n")


def unwrap(wire):
    """The original source of a script produced by isolate(); any other text
    (an internal script, an unwrapped script) is returned as it is. For tests
    and tools that look at what the agent wrote, not at the wrapper."""
    if not wire.startswith(ISOLATED):
        return wire
    for line in wire.splitlines():
        if line.startswith(_ISOLATED_SRC):
            import ast
            return ast.literal_eval(line[len(_ISOLATED_SRC):])
    return wire


CONFIRM_MODES = ("deny", "auto")
ENV_CONFIRM = "AGENTBRIDGE_CONFIRM"

# The boundary (decision 2026-09-08): the agent works inside the editor's undoable
# domain; everything beyond undo is the user's own action. Measured reasons: a
# model-supplied confirm flag was set without approval in 60 of 111 calls, and
# level switches and saves driven from the bridge crashed the editor twice. So
# there is no confirmation flow at all: destructive scripts are refused and the
# agent hands the step to the user. Levels were reopened on 2026-09-10 (D2):
# with script isolation the crash is gone, and a level switch is announced to
# the user first; the editor's own dialog covers unsaved changes. Saving stays
# the user's, except assets the agent created, saved through the bundled
# helper agent_bridge_assets.save_new (it refuses assets already on disk).
_DESTRUCTIVE_DEF = ("Destructive means beyond undo: saving the level or any existing asset, deleting, "
                    "renaming or moving assets, console commands, and touching the undo history. "
                    "Spawning, editing or destroying level actors, and creating or editing your own new "
                    "assets (Blueprints, variables, nodes, compile), are undoable and always allowed. "
                    "Creating a NEW level (new_level) or opening a level (load_level) is allowed too, but "
                    "tell the user first which level you open or create and why, before the switch; if the "
                    "current level has unsaved changes the editor asks the user in its own dialog. Saving "
                    "an asset YOU created in this run is done with `import agent_bridge_assets as aba; "
                    "aba.save_new(asset)`: it saves only when the asset's file does not yet exist on disk "
                    "and refuses otherwise; saving anything that already exists on disk is the user's.")

HANDOVER = ("Those destructive actions belong to the user, never to you: the executor rejects such "
            "scripts. Do the undoable part of the task, then stop and tell the user exactly what to do "
            "in the editor (which action, which asset or level, e.g. 'press Ctrl+S to save Main') with "
            "ask_user (MCP: unreal_wait_user) and wait for them; a handover the user has not been told about does not close "
            "the step.")


def default_confirm_mode():
    """Mode from the environment (AGENTBRIDGE_CONFIRM=deny|auto), default deny.
    deny = destructive scripts are refused and handed to the user (interactive
    use and the eval); auto = trusted scripts only, destructive scripts run."""
    mode = os.environ.get(ENV_CONFIRM, "deny").strip().lower()
    if mode not in CONFIRM_MODES:
        raise ValueError(f"{ENV_CONFIRM} must be one of {CONFIRM_MODES}, got {mode!r}")
    return mode


def confirm_text(mode):
    """The sentences about the destructive boundary that every runtime shows the
    model. One source of truth, so a tool description cannot drift from the gate."""
    if mode == "deny":
        return _DESTRUCTIVE_DEF + " " + HANDOVER
    if mode == "auto":
        return (_DESTRUCTIVE_DEF + " This session is a trusted script: destructive scripts run "
                "without confirmation; never stop to ask the user.")
    raise ValueError(f"unknown confirm mode {mode!r}")


def confirm_param_in_schema(mode):
    """There is no model-visible confirm flag in any mode (kept for callers)."""
    return False


ENV_ASK_END = "AGENTBRIDGE_ASK_ON_END"     # "0": the end-of-run summary has no Keep / Undo all buttons (no user)
MARKER_SCRIPT = INTERNAL + "import unreal\nprint('TOP ' + unreal.AgentBridgeBPLibrary.get_last_transaction_id())\n"
ASSETS_SCRIPT = (INTERNAL + "import unreal, json\nprint('ASSETS ' + json.dumps(sorted("
                 "unreal.EditorAssetLibrary.list_assets('/Game', recursive=True, include_folder=False))))\n")
SUMMARY_MAX_NAMES = 12     # names shown in the card text before "+N more"
SUMMARY_MAX_LIST = 40      # entries of created / removed / new_assets returned to the caller (3.7)


def unsaved_script(paths):
    """Script listing which of the given asset paths have no package file on
    disk (the bundled helper resolves the file; a load failure counts as
    unsaved, so nothing is claimed saved by mistake)."""
    return (INTERNAL + "import unreal, json, os\nimport agent_bridge_assets as aba\n"
            + "_paths = " + json.dumps(list(paths)) + "\n"
            "def _unsaved(p):\n"
            "    a = unreal.load_asset(p)\n"
            "    f = aba.package_file(a) if a else None\n"
            "    return f is None or not os.path.exists(f)\n"
            "print('UNSAVED ' + json.dumps([p for p in _paths if _unsaved(p)]))\n")


def above_script(marker):
    """Script asking how many applied transactions sit above the marker (door
    CountTransactionsAbove): exact Ctrl+Z count, -1 when the marker is gone."""
    return INTERNAL + f"import unreal\nprint('ABOVE', unreal.AgentBridgeBPLibrary.count_transactions_above({marker!r}))\n"


def load_tiers(path=_TIERS_PATH):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return {k: v for k, v in data.items() if not k.startswith("_")}


def classify(script, tiers=None):
    """Return 'destructive', 'mutate' or 'query'. Highest matching tier wins."""
    tiers = tiers or load_tiers()
    text = script.lower()
    for tier in ("destructive", "mutate"):
        for needle in tiers.get(tier, []):
            if needle.lower() in text:
                return tier
    return "query"


def destructive_needles(script, tiers=None):
    """The destructive keywords a script contains (so a refusal can name them:
    one trailing save_asset line gets a whole otherwise-undoable script refused,
    and the model must know which part to drop)."""
    tiers = tiers or load_tiers()
    text = script.lower()
    return [n for n in tiers.get("destructive", []) if n.lower() in text]


class Executor:
    def __init__(self, send=transport.send, audit_path=None, tiers=None, auto_confirm=False, confirm_mode=None,
                 post=None, ask_on_end=None, run_update=None, answer=None, status=None, result=None):
        self._send = send
        self._status = status or transport.status    # job status, for jobs that came back BLOCKED / TIMEOUT
        self._result = result or transport.result    # their outcome once the editor finished them
        self._post = post or transport.post          # end-of-run buttons into the Monitor (returns at once)
        self._run_update = run_update or transport.run_update   # the run's card in the Monitor (title, steps, state)
        self._answer = answer or transport.answer    # answers the previous job's Keep / Undo all when a new job starts
        self._run = None                             # set between begin_run() and end_run()
        self._run_count = 0
        self._open_question = None                   # the last finished job's Keep / Undo all, until it is decided
        self.session = None                          # the agent session that owns the cards (transport.attach)
        # Keep / Undo all buttons on the end-of-run summary when a user exists (the eval sets "0").
        self.ask_on_end = (os.environ.get(ENV_ASK_END, "1") != "0") if ask_on_end is None else bool(ask_on_end)
        # confirm_mode wins; auto_confirm=True is the old spelling of "auto"; else the environment.
        self.confirm_mode = confirm_mode or ("auto" if auto_confirm else default_confirm_mode())
        if self.confirm_mode not in CONFIRM_MODES:
            raise ValueError(f"confirm_mode must be one of {CONFIRM_MODES}, got {self.confirm_mode!r}")
        self.dedupe = True                  # eval ablation switch
        self._tiers = tiers or load_tiers()
        self._seen = {}            # op_id -> result dict (successful ops)
        self._partial = {}         # op_id -> result dict (failed ops that had already created actors)
        self._audit_path = audit_path or os.path.join(os.getcwd(), "logs", "audit.jsonl")

    # ---- public --------------------------------------------------------

    def run(self, script, op_id=None, confirm=False, step=None):
        """Execute one script under the safety policy. Returns a result dict
        shaped like transport.send() plus 'tier', 'op_id', 'note'. `step` is
        the 1-based plan step this script belongs to (see set_plan), or a list
        of steps when one script covers several; without it the script counts
        for the step in progress, else the first pending."""
        t0 = time.time()
        tier = classify(script, self._tiers)
        note = ""
        tag_note = self.tag_note(step) if self._run is not None else ""   # advisory only: the script runs either way
        if self._run is not None:
            if self._run.get("state") == "waiting":
                self.resume_run()                      # the answer came (MCP: the model just goes on)
            if not self._run["visible"]:
                self._run["visible"] = True            # the job talks to the editor: now it has a card
                self._keep_previous_job()              # a new job is in: the last one's Undo all is over
                # The run's undo marker is taken now, not in begin_run (m6, 2026-09-10): between
                # begin_run and the first script the user may still click the previous job's
                # Undo all, and that undo must not be counted as this run's.
                self._run["marker"] = self._run["last_top"] = self._top_transaction()
                self._push_run()
            self._enter_steps(step)

        # 2. dedupe
        if self.dedupe and op_id and op_id in self._seen:
            result = dict(self._seen[op_id])
            result["note"] = f"duplicate op_id '{op_id}': returned the earlier result, script NOT re-executed"
            self._audit(op_id, tier, result, t0, deduped=True)
            return result
        if self.dedupe and op_id and op_id in self._partial and self._partial[op_id].get("unfinished"):
            settled = self._settle_unfinished(op_id)          # the editor may have finished it meanwhile
            if settled is not None:
                settled = dict(settled)
                settled["note"] = (f"op_id '{op_id}' came back BLOCKED or TIMEOUT earlier and has finished in the editor "
                                   "since; this is its real result. Script NOT re-executed.")
                if self._run is not None:
                    settled["plan"] = self.plan_state()
                self._audit(op_id, tier, settled, t0, deduped=True)
                return settled
        if self.dedupe and op_id and op_id in self._partial:
            result = dict(self._partial[op_id])
            if result.get("unfinished"):
                result["note"] = (f"op_id '{op_id}' was submitted earlier and is still running in the editor "
                                  f"(job {result.get('job')}). Script NOT re-executed. Ask the user to close any "
                                  "dialog, then send this op_id again: once the job has finished you get its "
                                  "real result.")
            else:
                done = result.get("created_before_error", []) + result.get("assets_before_error", [])
                result["note"] = (f"op_id '{op_id}' already ran part-way and created: {', '.join(done)}"
                                  + (f"; removed: {', '.join(result['removed_before_error'])}" if result.get("removed_before_error") else "")
                                  + ". Script NOT re-executed (running it again would create them again). "
                                  "Continue on what exists with a NEW op_id, or ask the user to Ctrl+Z.")
            self._audit(op_id, tier, result, t0, deduped=True)
            return result

        # 3. gate: beyond undo is the user's; `confirm` is accepted for old callers and ignored
        if tier == "destructive" and self.confirm_mode == "deny":
            needles = destructive_needles(script, self._tiers)
            result = {"success": False, "output": [],
                      "error": ("REJECTED, script was NOT executed: it contains " + ", ".join(needles) +
                                ", which is beyond undo (save, delete/rename/move assets, "
                                "console or undo commands) and belongs to the user. Resubmit the script "
                                "WITHOUT that part (a new op_id) so the undoable work still happens, then "
                                "stop and tell the user exactly what to do in the editor and wait."),
                      "tier": tier, "op_id": op_id, "note": "gated"}
            if self._run is not None:
                self._run["scripts"] += 1
                self._run["gated"] += 1
                if self._run["current"]:
                    # The step is the user's own action now: the row says "waiting for you",
                    # not "skipped" (a refused save was shown as skipped, 2026-09-09).
                    for i in self._run["current"]:
                        self._run["steps"][i]["status"] = "waiting"
                        self._run["steps"][i]["asked"] = False      # settled only once the user has been told (D4c)
                    self._run["current"] = []
                    self._push_run()
            self._audit(op_id, tier, result, t0)
            return result

        # 4. execute (no folding, no automatic rollback -- see module docstring)
        mutated = tier in ("mutate", "destructive")
        before = self._actors() if mutated else None                 # {name: label}; None: query, or the snapshot failed
        assets_before = self._asset_paths() if mutated else None     # the asset registry, for assets created part-way (item 7)
        marker = self._top_transaction() if (mutated and self._run is not None) else None
        if (mutated and self._run is not None and self._run["last_top"] is not None
                and marker is not None and marker != self._run["last_top"]):
            self._run["user_edits"] = True      # the undo stack moved between two agent scripts: the user's doing
        try:
            result = self._send(isolate(script))     # the wire text is wrapped; everything else sees `script`
        except KeyboardInterrupt:
            # Ctrl+C while the editor may still be running the script (m8): the card says so
            # before the interrupt travels on; the job's owner decides what to do with the run.
            if self._run is not None and self._run["current"]:
                for i in self._run["current"]:
                    self._run["steps"][i]["status"] = "interrupted"
                self._run["current"] = []
                self._push_run()
            raise
        except Exception as e:                   # the editor is closed or the bridge is down: a failed result,
            result = {"success": False, "output": [],   # so the step is marked failed and the model decides
                      "error": f"cannot reach the editor: {e}. Is the editor open with the AgentBridge plugin?"}
        created, removed, new_assets = [], [], []     # display labels and asset paths, for the note and the run summary
        if result.get("blocked") or result.get("timed_out"):
            # The script may still be running behind a dialog: no actor diff, no retry advice
            # (the error text says what to do), and the op_id is protected from a blind re-run.
            result["unfinished"] = True
        elif mutated:
            after = self._actors()
            assets_after = self._asset_paths()
            if before is not None and after is not None:
                new_names = [n for n in after if n not in before]
                created = [after[n] or n for n in new_names]
                removed = [before[n] or n for n in before if n not in after]
            if assets_before is not None and assets_after is not None:
                new_assets = sorted(assets_after - assets_before)
            if not result.get("success"):
                if before is None or after is None or assets_before is None or assets_after is None:
                    note = ("script failed; the executor could not check the level for partial changes "
                            "(actor or asset snapshot failed). Do NOT resend blindly: query the level first.")
                elif created or removed or new_assets:
                    # Nobody is asked mid-run: continue, unless the rest of the job depends on this step.
                    # The diff covers actors created, actors removed and assets created (2026-09-11: a
                    # Blueprint built and compiled before a failed save read "before creating anything",
                    # and the agent re-created it).
                    shown = [f"{after[n]} (name {n})" if after[n] and after[n] != n else n for n in new_names]
                    facts = []
                    if shown:
                        facts.append("these actors were ALREADY created and are still in the scene: " + ", ".join(shown))
                    if new_assets:
                        facts.append("these assets were ALREADY created and exist in memory (load them by path): " + ", ".join(new_assets))
                    if removed:
                        facts.append("these actors were ALREADY removed from the scene: " + ", ".join(removed))
                    advice = []
                    if shown or new_assets:
                        advice.append("Do NOT create them again: continue from the failed line by operating on what "
                                      "exists (find actors by label or name, load assets by path, set the remaining "
                                      "properties)")
                    if removed:
                        advice.append("Do not try to destroy them again: treat them as gone")
                    note = ("PARTIAL STATE: the script failed part-way, but " + "; ".join(facts) + ". " +
                            ". ".join(advice) + ", then go on with the remaining steps. Only if the remaining steps "
                            "cannot proceed without this one, stop and tell the user what failed and what is "
                            "in the level. The user decides Keep or Undo all when the whole job is finished.")
                    if created:
                        result["created_before_error"] = created
                    if new_assets:
                        result["assets_before_error"] = new_assets
                    if removed:
                        result["removed_before_error"] = removed
                else:
                    note = ("script failed before creating anything; fix the error and resend "
                            "with the same op_id.")

        if result.get("success"):
            # A DeprecationWarning is not a failure (decision, 2026-09-08). Keep it out of
            # the output the model reads as "what happened" and say so, because one
            # warning line made a model redo a whole successful script.
            warns = [l for l in result.get("output", []) if "DeprecationWarning" in l]
            if warns:
                result["output"] = [l for l in result.get("output", []) if "DeprecationWarning" not in l]
                result["warnings"] = warns
                note = (f"{len(warns)} DeprecationWarning line(s) moved to 'warnings'. Warnings are "
                        "informational: the script SUCCEEDED, do not run it again; prefer the "
                        "suggested API next time.")

        result["tier"] = tier
        result["op_id"] = op_id
        result["note"] = " ".join(x for x in (tag_note, note) if x)
        if self._run is not None:
            result["plan"] = self.plan_state()       # expected against actual, for the model to compare
        if result.get("success") and op_id:
            self._seen[op_id] = result
        elif op_id and (result.get("created_before_error") or result.get("assets_before_error")
                        or result.get("removed_before_error") or result.get("unfinished")):
            self._partial[op_id] = result
        if self._run is not None:
            self._track(op_id, result, created, removed, mutated)
        self._audit(op_id, tier, result, t0)
        return result

    # ---- runs: one user instruction, summarised once at the end -------

    def begin_run(self, label=""):
        """Start a run: forget op_ids and record the asset list, so end_run()
        can say what changed, and prepare the run's card for the Monitor. The
        run's undo marker (the top transaction) is taken later, when the first
        script goes to the editor (see run()). A run still open is closed
        first (its summary is never lost)."""
        if self._run is not None:
            self.end_run()
        self.reset()
        self._run_count += 1
        self._run = {"id": f"r-{time.strftime('%Y%m%d-%H%M%S')}-{self._run_count}", "title": "",
                     "label": (label or "").strip().replace("\n", " ")[:200], "t0": time.time(),
                     "started": time.strftime("%H:%M:%S"), "steps": [], "current": [],
                     "visible": False,                    # the card exists only once a script goes to the editor
                     "marker": None, "last_top": None,    # taken with the first script (m6)
                     "finish_refused": False,             # finish_check returns the open rows once per run
                     "open_jobs": [],                     # BLOCKED / TIMEOUT scripts: (op_id, job, step indices), reconciled later
                     "assets": self._asset_paths(),
                     "scripts": 0, "ok": 0, "failed": 0, "gated": 0, "unfinished": 0,
                     "mutate_scripts": 0, "partial": [], "created": [], "removed": [], "user_edits": False}
        return self._run

    def wait_for_user(self, question):
        """The model ended its turn with a question: the run stays open, the
        card says so, and the user's next message continues the same run.
        Every step the gate handed to the user ("waiting") is now marked asked:
        the user has heard about it, so it counts as settled for finish (D4c).
        A handover the model never mentioned to the user keeps the job open."""
        r = self._run
        if r is None:
            return None
        r["state"] = "waiting"
        r["summary"] = "Waiting for your answer: " + str(question or "").strip().replace("\n", " ")[:200]
        for s in r["steps"]:
            if s["status"] == "waiting":
                s["asked"] = True
        self._push_run()                    # a question before any script leaves no card either
        return r["id"]

    # A step with a result the model need not revisit: finished, or handed to the user.
    # A "waiting" row counts only once the model has told the user (wait_for_user marks it
    # asked): a refused save nobody heard about cannot close a job (D4c, 2026-09-10).
    SETTLED = ("done", "waiting")

    @classmethod
    def _settled(cls, s, status=None):
        status = s["status"] if status is None else status
        if status == "waiting":
            return bool(s.get("asked"))
        return status in cls.SETTLED

    def plan_complete(self):
        """Every step is finished or handed to the user and the user was told
        (ask_user). A failed step is not settled. Without a plan: False."""
        return bool(self._run and self._run["steps"]) and not self.unresolved()

    def unresolved(self):
        """The rows that are not settled, in the user's words, for the model."""
        r = self._run
        if r is None or not r["steps"]:
            return ["no plan: call set_plan first"]
        out = []
        for i, s in enumerate(r["steps"], 1):
            label = s["label"]
            # A step in progress is judged by its last script: succeeded = settled, failed = failed.
            status = s["status"]
            if status == "active" and s["ok"] is True:
                status = "done"
            elif status == "active" and s["ok"] is False:
                status = "failed"
            if status == "failed":
                out.append(f"{i}. {label} (failed: retry it on what already exists, never by re-creating it, or finish and say so in your note)")
            elif status == "interrupted":
                out.append(f"{i}. {label} (interrupted: retry it on what already exists, or finish and say so in your note)")
            elif status == "waiting" and not s.get("asked"):
                out.append(f"{i}. {label} (handed to the user: tell them what to do with ask_user (MCP: unreal_wait_user))")
            elif not self._settled(s, status):
                state = "in progress" if status == "active" else "not started"
                out.append(f"{i}. {label} ({state})")
        return out

    def plan_state(self):
        """The status of every step, returned with every script result so the
        model sees the card the user sees before it decides to finish."""
        r = self._run
        if r is None:
            return []
        return [{"step": i, "label": s["label"], "status": s["status"]} for i, s in enumerate(r["steps"], 1)]

    def finish_check(self):
        """The rows that are not settled, ONCE per run (None = finish is
        accepted). The first finish with open rows comes back with the list,
        so the model can retry a failed step, tell the user about a handover,
        or finish again saying why a step was left; the second finish is
        accepted whatever the rows say, and the card shows them as they are.
        Refusing every time (the contract of 2026-09-09) made a weak model loop
        for twelve turns after the level was already right; the one diff is
        what the capable models used (they resolved it in one turn)."""
        r = self._run
        if r is None:
            return None
        for op_id, _job, _steps in list(r["open_jobs"]):
            self._settle_unfinished(op_id)      # a script that finished behind a dialog is not an open row
        gaps = self.unresolved()
        if not gaps or r.get("finish_refused"):
            return None
        r["finish_refused"] = True
        return ("the plan is not complete. " + "; ".join(gaps) +
                ". Retry, ask the user, or call finish again with a note that says what was left and why "
                "(a second finish is accepted as it is; the card shows the rows as they are).")

    def tag_note(self, step):
        """Advisory text for a script whose tag does not match the plan: no
        tag while a plan exists, or a step number outside it. The script runs;
        only the card is affected (no row is updated), and the note says so.
        Until 2026-09-10 such scripts were refused before they ran (the plan
        contract); the refusals cost every model turns and a capable model
        two scripts, and protected nothing the level check did not."""
        r = self._run
        if r is None or not r["steps"]:
            return ""
        wanted = step if isinstance(step, (list, tuple)) else [step]
        tags = [x for x in wanted if isinstance(x, int) and not isinstance(x, bool)]
        if not tags:
            return ("untagged: the script ran, but no row of the user's card was updated; tag every script "
                    "with the plan step it does (`step`, or `steps` for several).")
        bad = [x for x in tags if not 1 <= x <= len(r["steps"])]
        if bad:
            return (f"step {bad[0]} is not in the plan (the plan has {len(r['steps'])} step(s)): the script ran, "
                    "but that tag updated no row; call set_plan to add the step, then tag scripts with it.")
        return ""

    def resume_run(self):
        """The user answered: the run goes on (same card, same marker, same plan)."""
        r = self._run
        if r is None:
            return None
        r["state"] = "running"
        r["summary"] = ""
        self._push_run()
        return r["id"]

    def set_plan(self, title, steps):
        """The model's plan: a short title and the steps in the user's terms,
        the rows of the run's card. A step is a label (a string; a dict with
        a "label" key is accepted from older callers, any other key is
        ignored). Call it again whenever the plan changes. A re-plan (D4,
        2026-09-10):

        - a plan needs at least one step with a label; an empty plan is refused
          and the current plan stays as it is (returns a refusal, not "plan set");
        - a row is identified by its trimmed label. A row that ran (status not
          pending: active, done, failed, waiting, interrupted) is reused when
          the new list carries the same label, keeping its result; a label the
          plan did not have is a new row, in the order given; a renamed step is
          therefore a new step; a pending row left out is dropped;
        - rows that ran but are absent from the new list are appended at the
          end unchanged: a re-plan can never remove a row that ran, so it can
          never erase evidence of a failure or a handover.

        There is no per-step "op" any more (the todo/skip vocabulary of the
        2026-09-09 contract): a step the model will not do is simply not
        listed, or is left not started and explained in the finish note; the
        card then reads "skipped". Returns "plan set: ..." on success (the loop
        keys on that prefix)."""
        r = self._run
        if r is None:
            return "no run is open"
        labels = []
        for item in list(steps or [])[:12]:
            raw = item.get("label", "") if isinstance(item, dict) else item
            label = str(raw or "").strip().replace(chr(10), " ")[:120]
            if label:
                labels.append(label)
        if not labels:
            return "a plan needs at least one step (a label in the user's words); the current plan is unchanged."
        r["title"] = str(title or "").strip().replace(chr(10), " ")[:60]
        old = r["steps"]
        ran = [s for s in old if s["status"] != "pending"]
        by_label = {}
        for s in ran:
            by_label.setdefault(s["label"], []).append(s)    # the same label twice: matched in order
        new = []
        for label in labels:
            prev = by_label.get(label)
            if prev:
                new.append(prev.pop(0))                        # a step that ran keeps its result
            else:
                new.append({"label": label, "status": "pending", "attempt": 0, "ok": None})
        kept = {id(row) for row in new}
        new.extend(s for s in ran if id(s) not in kept)        # ran, not listed again: kept at the end, unchanged
        current_rows = [old[i] for i in r["current"] if i < len(old)]
        r["steps"] = new
        r["current"] = [i for i, row in enumerate(new) if any(row is c for c in current_rows)]
        self._push_run()                    # shown only once the job talks to the editor
        return f"plan set: {len(new)} step(s)"

    def _enter_steps(self, step):
        """A script is about to run for plan step(s) `step`: one 1-based number,
        or a list when one script covers several steps (the model lists them
        all; nothing is inferred, so a step the model skipped stays unstarted).
        Steps in progress that the script does not cover are finished (done or
        failed by their last script); a step entered again after a failure
        shows the attempt count."""
        r = self._run
        steps = r["steps"]
        if not steps:
            return
        wanted = step if isinstance(step, (list, tuple)) else [step]
        indices = [int(x) - 1 for x in wanted if isinstance(x, int) and not isinstance(x, bool) and 1 <= x <= len(steps)]
        if not indices:
            return                                              # plan_check refused it before execution
        for i in r["current"]:
            if i not in indices:
                self._close_step(i)
        for i in indices:
            s = steps[i]
            if s["status"] != "active":
                s["status"] = "active"
                s["attempt"] = s["attempt"] + 1 if s["attempt"] else 1
            elif s["ok"] is False:
                s["attempt"] += 1                               # retry after a failure
        r["current"] = indices
        self._push_run()

    def _close_step(self, i):
        s = self._run["steps"][i]
        if s["ok"] is None:
            s["status"] = "pending"
        else:
            s["status"] = "done" if s["ok"] else "failed"

    def _push_run(self):
        """The run's card in the Monitor: stateless replace, cheap, never fatal.
        Nothing is pushed until a script has gone to the editor (decision
        2026-09-09: a card exists only when the agent talks to Unreal; a plan
        alone, a question alone or a chat-only turn leaves no card)."""
        r = self._run
        if r is None or not r["visible"]:
            return
        try:
            self._run_update({"id": r["id"], "session": self.session or "", "title": r["title"], "label": r["label"],
                              "state": r.get("state", "running"),
                              "duration_s": r.get("duration_s", 0.0), "started": r["started"],
                              "steps": [{"label": s["label"], "status": s["status"], "attempt": s["attempt"]}
                                        for s in r["steps"]],
                              "summary": r.get("summary", "")})
        except Exception:
            pass

    def end_run(self, reason=""):
        """Close the run. Returns the summary dict (None if no run was open),
        finishes the run's card in the Monitor and, when there is something to
        undo and a user exists, puts Keep / Undo all buttons in the card.
        `reason` "max_steps" or "repeat" (the loop stopped the model) or
        "session" (the user left) keeps untouched steps "not started"; otherwise the model
        chose to end and they read "skipped". `undo_steps` is the exact number of transactions above the
        run's marker, -1 when the marker is gone (undo history reset or
        trimmed), None when the plugin cannot say."""
        r, self._run = self._run, None
        if r is None:
            return None
        self._run = r
        for op_id, _job, _steps in list(r["open_jobs"]):
            self._settle_unfinished(op_id)                     # a dialog closed since: count the real outcome
        self._run = None
        if r["current"]:
            self._run = r
            for i in r["current"]:
                self._close_step(i)
            self._run = None
        for s in r["steps"]:
            if s["status"] == "pending" and reason not in ("max_steps", "session", "repeat"):
                s["status"] = "skipped"             # the model ended the job and never started this step
        top = self._top_transaction()
        user_edits = r["user_edits"] or (r["last_top"] is not None and top is not None and top != r["last_top"])
        steps = self._above(r["marker"]) if r["marker"] is not None else None
        after = self._asset_paths()
        new_assets = sorted(after - r["assets"]) if (after is not None and r["assets"] is not None) else []
        unsaved = self._unsaved_assets(new_assets) if new_assets else []     # None = the editor could not say
        # The lists go back to the caller capped (3.7: 4,245 actors made an 86k-character
        # reply); the count fields carry the truth and the card text says "+N more".
        summary = {"id": r["id"], "title": r["title"], "label": r["label"],
                   "duration_s": round(time.time() - r["t0"], 1),
                   "scripts": r["scripts"], "ok": r["ok"], "failed": r["failed"], "gated": r["gated"],
                   "unfinished": r["unfinished"], "partial": r["partial"],
                   "created": r["created"][:SUMMARY_MAX_LIST], "created_count": len(r["created"]),
                   "removed": r["removed"][:SUMMARY_MAX_LIST], "removed_count": len(r["removed"]),
                   "new_assets": new_assets[:SUMMARY_MAX_LIST], "new_assets_count": len(new_assets),
                   "unsaved_assets": (unsaved[:SUMMARY_MAX_LIST] if unsaved is not None else None),
                   "unsaved_assets_count": (len(unsaved) if unsaved is not None else None),
                   "mutate_scripts": r["mutate_scripts"],
                   "undo_steps": steps, "user_edits": user_edits,
                   "steps": [{"label": s["label"], "status": s["status"], "attempt": s["attempt"]} for s in r["steps"]]}
        lines = self.summary_lines(summary)
        summary["text"] = "\n".join(lines)
        summary["card"] = r["visible"]      # False: a chat-only turn, no card was made
        # The card already shows the title and "Run finished in N s": its summary is the facts only.
        r["state"], r["duration_s"], r["summary"] = "finished", summary["duration_s"], "\n".join(lines[2:] if r["label"] else lines[1:])
        self._run = r
        self._push_run()
        self._run = None
        # Something to undo and a user to ask: Keep / Undo all inside the card, and the plugin
        # undoes the whole run on "Undo all" (it holds the marker). Otherwise no question.
        undoable = bool(r["mutate_scripts"]) and steps is not None and steps > 0
        summary["question"] = None
        if self.ask_on_end and undoable:
            try:
                summary["question"] = self._post("Keep everything, or undo the whole run?",
                                                 ["Keep", "Undo all"], "Run finished", r["marker"], run=r["id"])
                self._open_question = summary["question"]
            except Exception:
                pass                            # no editor: the summary still goes back to the caller
        return summary

    def _keep_previous_job(self):
        """The rule (2026-09-09): Undo all is for the newest finished job
        only. Once the next job sends its first script, the previous job's
        open Keep / Undo all is answered Keep (the plugin does the same on its
        own when the undo history moves, e.g. the user's own edit)."""
        qid, self._open_question = self._open_question, None
        if qid:
            try:
                self._answer(qid, "Keep")
            except Exception:
                pass                            # already answered, forgotten, or no editor

    @staticmethod
    def _names(names, total=None):
        """A few names and "+N more"; `total` is the real count when `names`
        is already the capped list of the summary dict."""
        shown = names[:SUMMARY_MAX_NAMES]
        more = (len(names) if total is None else total) - len(shown)
        return ", ".join(shown) + (f" (+{more} more)" if more else "")

    @staticmethod
    def summary_text(s):
        return "\n".join(Executor.summary_lines(s))

    @staticmethod
    def summary_lines(s):
        """The end-of-run summary, short and in the user's terms (labels, not
        internal names; skills/conventions/monitor.md). One fact per line:
        duration, the instruction, the facts, the Ctrl+Z sentence."""
        lines = [f"Run finished in {s['duration_s']:.0f} s."]
        if s["label"]:
            lines.append(s["label"][:80] + ("..." if len(s["label"]) > 80 else ""))
        facts = [f"{s['scripts']} script(s), {s['ok']} ok" +
                 (f", {s['failed']} failed" if s["failed"] else "") +
                 (f", {s['gated']} handed to you" if s["gated"] else "") +
                 (f", {s['unfinished']} still running or blocked behind a dialog" if s.get("unfinished") else "")]
        if s["created"]:
            facts.append("created " + Executor._names(s["created"], s.get("created_count")))
        if s.get("removed"):
            facts.append("removed " + Executor._names(s["removed"], s.get("removed_count")))
        if s["new_assets"]:
            facts.append("new assets " + Executor._names(s["new_assets"], s.get("new_assets_count")))
        lines.append(". ".join(facts) + ".")
        if s["partial"]:
            lines.append(f"{len(s['partial'])} script(s) failed part-way; their changes are left in place.")
        if s["mutate_scripts"]:
            steps = s["undo_steps"]
            if steps is None:
                lines.append("Ctrl+Z steps through the run's changes one by one.")
            elif steps < 0:
                lines.append("The undo history was reset or trimmed during the run, so the Ctrl+Z count cannot "
                             "be given; Ctrl+Z steps through what is left one by one.")
            elif steps == 0:
                lines.append("Nothing is left to undo from this run.")
            else:
                lines.append(f"Ctrl+Z {steps} time(s) returns the level to before this run" +
                             (" (that includes your own edits or selections meanwhile)" if s["user_edits"] else "") + ".")
            unsaved = s.get("unsaved_assets")
            total = s.get("new_assets_count") or len(s["new_assets"])
            n_unsaved = s.get("unsaved_assets_count") if unsaved is not None else None
            if s["new_assets"] and (unsaved is None or (n_unsaved or len(unsaved)) >= total):
                # the editor could not say which are on disk, or none of them is: the general rule
                lines.append("New assets not saved with save_new exist only in memory: save them (Save All) "
                             "or they are lost when the editor closes. Undo all does not remove them unless "
                             "they were created inside a transaction; delete unwanted ones in the Content "
                             "Browser.")
            elif s["new_assets"] and not unsaved:
                lines.append(f"All {total} new asset(s) are saved.")
            elif unsaved:
                saved = [a for a in s["new_assets"] if a not in unsaved]
                lines.append("Saved: " + Executor._names(saved, total - (n_unsaved or len(unsaved))) +
                             ". Not yet saved (in memory only, lost when the editor closes): " +
                             Executor._names(unsaved, n_unsaved) +
                             ". Save them with Save All, or delete them in the Content Browser.")
        return lines

    def _track(self, op_id, result, created, removed, mutated):
        r = self._run
        r["scripts"] += 1
        if result.get("success"):
            r["ok"] += 1
        elif result.get("unfinished"):
            r["unfinished"] += 1
            r["open_jobs"].append((op_id, result.get("job"), list(r["current"])))
        else:
            r["failed"] += 1
            if result.get("created_before_error") or result.get("assets_before_error") or result.get("removed_before_error"):
                r["partial"].append(op_id or "unnamed")
        r["created"].extend(created)
        r["removed"].extend(removed)
        if mutated:
            r["mutate_scripts"] += 1
            r["last_top"] = self._top_transaction()
        if r["current"]:
            # Only the steps the script was tagged with: nothing is inferred (2026-09-09: inferring
            # "earlier steps were done too" marked a step the user had asked to skip as finished).
            for i in r["current"]:
                r["steps"][i]["ok"] = bool(result.get("success"))
            self._push_run()

    def _settle_unfinished(self, op_id):
        """A script that came back BLOCKED (a dialog) or TIMEOUT is recorded as
        unfinished; the editor finishes it when the dialog closes, and nothing
        on the client side used to look again (2026-09-11: the run summary
        said "1 still running or blocked behind a dialog" for an import that
        had long completed). Ask the editor: when the job is done, fetch its
        outcome, replace the record (seen / partial, the run's counters, the
        step rows) and return the fresh result; else None. The actor diff of
        that script is lost (its snapshot was taken before it ran), so the
        summary's created list does not gain its actors; the Ctrl+Z count is
        exact anyway (counted above the marker at the end)."""
        old = self._partial.get(op_id)
        job = (old or {}).get("job")
        if not old or not old.get("unfinished") or not job:
            return None
        try:
            if self._status(job).get("state") != "done":
                return None
            fresh = self._result(job)
        except Exception:
            return None
        fresh["tier"] = old.get("tier")
        fresh["op_id"] = op_id
        del self._partial[op_id]
        if fresh.get("success"):
            self._seen[op_id] = fresh
        r = self._run
        if r is not None:
            for entry in list(r["open_jobs"]):
                if entry[0] != op_id:
                    continue
                r["open_jobs"].remove(entry)
                r["unfinished"] -= 1
                if fresh.get("success"):
                    r["ok"] += 1
                else:
                    r["failed"] += 1
                for i in entry[2]:
                    if i < len(r["steps"]):
                        s = r["steps"][i]
                        s["ok"] = bool(fresh.get("success"))
                        if s["status"] in ("active", "done", "failed"):
                            s["status"] = "done" if fresh.get("success") else "failed"
                self._push_run()
        return fresh

    def _above(self, marker):
        """Applied transactions above the marker (door CountTransactionsAbove):
        an int, -1 when the marker is no longer on the stack, None when the
        plugin cannot answer (older plugin, bridge down)."""
        try:
            for line in self._send(above_script(marker)).get("output", []):
                if line.startswith("ABOVE "):
                    return int(line.split()[1])
        except Exception:
            pass
        return None

    def _unsaved_assets(self, paths):
        """Which of the run's new assets have no package file on disk yet
        (2026-09-11: the summary used to say every new asset was unsaved,
        also right after save_new had saved them all). Asked from the
        editor through the bundled helper's package_file; None when the
        editor could not answer, so the caller falls back to the general
        sentence instead of a wrong specific one."""
        try:
            r = self._send(unsaved_script(paths))
            for line in r.get("output", []):
                if line.startswith("UNSAVED "):
                    return json.loads(line[len("UNSAVED "):])
        except Exception:
            pass
        return None

    def _asset_paths(self):
        """Object paths of every asset under /Game; None if the query failed."""
        try:
            for line in self._send(ASSETS_SCRIPT).get("output", []):
                if line.startswith("ASSETS "):
                    return set(json.loads(line[len("ASSETS "):]))
        except Exception:
            pass
        return None

    def _top_transaction(self):
        """Marker for a later undo: id of the top undo entry (same door as the eval referee)."""
        try:
            for line in self._send(MARKER_SCRIPT).get("output", []):
                if line.startswith("TOP"):
                    return line.split(" ", 1)[1].strip() if " " in line else ""
        except Exception:
            pass
        return None

    def _actors(self):
        """All level actors right now as {name: label} (cheap query; used to
        report partial state and the run summary). None when the snapshot
        failed: callers must not treat that as an empty level."""
        try:
            r = self._send(SNAPSHOT_ACTORS)
            for line in r.get("output", []):
                if line.startswith("ACTORS "):
                    return {name: label for name, label in json.loads(line[len("ACTORS "):])}
        except Exception:
            pass
        return None

    def reset(self):
        """Forget seen and partial op_ids (new task / new eval run)."""
        self._seen.clear()
        self._partial.clear()

    # ---- internal ------------------------------------------------------

    def _audit(self, op_id, tier, result, t0, deduped=False):
        record = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "op_id": op_id,
            "tier": tier,
            "success": bool(result.get("success")),
            "deduped": deduped,
            "note": result.get("note", ""),
            "error": (result.get("error") or "")[:300],
            "duration_ms": int((time.time() - t0) * 1000),
        }
        os.makedirs(os.path.dirname(self._audit_path), exist_ok=True)
        with open(self._audit_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
