"""
Offline unit tests for bridge/executor.py. No editor needed: a FakeEditor
stands in for transport.send, so every safety feature is checked
deterministically and the test says PASS/FAIL by exit code.

    python bridge/test_executor.py            (exit code 0 = all green)
    python bridge/test_executor.py -v

What is covered: tier classification, op_id dedupe (on, off, failed op is
retryable), destructive gate (confirm, auto_confirm), PARTIAL STATE note after
a failed mutate script, query scripts skipping the actor snapshot, audit
records, reset(), script isolation (the wrapper, its line numbers), the plan
contract (empty plan, re-plan by label, handovers settled only once asked),
the run marker taken with the first script, Ctrl+C during a script, capped
summary lists. One expected failure documents a known tiering gap.
"""
import json
import os
import re
import sys
import tempfile
import traceback
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import executor  # noqa: E402

SPAWN = "import unreal\nunreal.get_editor_subsystem(unreal.EditorActorSubsystem).spawn_actor_from_class(unreal.PointLight, unreal.Vector(0, 0, 300))\n"
QUERY = "import unreal\nprint(len(unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors()))\n"
DELETE_ASSET = "import unreal\nunreal.EditorAssetLibrary.delete_asset('/Game/Nope')\n"


class FakeEditor:
    """Holds a set of actor names and answers scripts like the plugin would.
    `on_script` lets a test decide what a non-snapshot script does."""

    def __init__(self):
        self.actors = {"Floor", "SkyLight_0"}
        self.labels = {}                     # name -> label when it differs from the name
        self.sent = []                       # the agent's scripts that reached the 'editor' (unwrapped), snapshots excluded
        self.wire = []                       # the same scripts exactly as sent (the isolation wrapper included)
        self.on_script = lambda script: {"success": True, "output": ["ok"], "error": ""}
        self.stack = []                      # undo stack: (transaction id, actor created by it)
        self.assets = {"/Game/Main.Main"}    # asset registry
        self.posts = []                      # banners posted to the Monitor: (text, options, title, undo_to, run)
        self.cards = []                      # every run card pushed to the Monitor, in order
        self.answers = []                    # (question id, option) answered through the op
        self.above_door = True               # False = older plugin without CountTransactionsAbove
        self.snapshot_fails = False          # True = the actor snapshot script errors

    def spawn(self, name):
        """A spawn is one transaction on the undo stack (like the real editor)."""
        self.actors.add(name)
        self.stack.append((f"tx{len(self.stack) + 1}", name))

    def post(self, text, options, title=None, undo_to=None, run=None):
        self.posts.append((text, list(options), title, undo_to, run))
        return f"q-{len(self.posts):04d}"

    def run_update(self, run):
        self.cards.append(json.loads(json.dumps(run)))   # a copy, like a wire message
        return True

    def answer(self, question_id, option):
        self.answers.append((question_id, option))
        return {"ok": True}

    def send(self, script, timeout=None):
        if script == executor.SNAPSHOT_ACTORS:
            if self.snapshot_fails:
                return {"success": False, "output": [], "error": "Traceback: snapshot exploded"}
            pairs = [[n, self.labels.get(n, n)] for n in sorted(self.actors)]   # label defaults to the name
            return {"success": True, "output": ["ACTORS " + json.dumps(pairs)], "error": ""}
        if script == executor.MARKER_SCRIPT:
            return {"success": True, "output": ["TOP " + (self.stack[-1][0] if self.stack else "")], "error": ""}
        if script.startswith(executor.INTERNAL) and "count_transactions_above" in script:
            if not self.above_door:
                return {"success": False, "output": [], "error": "AttributeError: no count_transactions_above"}
            marker = re.search(r"count_transactions_above\('([^']*)'\)", script).group(1)
            ids = [tx for tx, _ in self.stack]
            n = len(ids) if marker == "" else (len(ids) - 1 - ids.index(marker) if marker in ids else -1)
            return {"success": True, "output": [f"ABOVE {n}"], "error": ""}
        if script == executor.ASSETS_SCRIPT:
            return {"success": True, "output": ["ASSETS " + json.dumps(sorted(self.assets))], "error": ""}
        self.wire.append(script)
        self.sent.append(executor.unwrap(script))     # tests reason about what the agent wrote
        return self.on_script(self.sent[-1])


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.editor = FakeEditor()
        self.tmp = tempfile.TemporaryDirectory()
        self.audit = os.path.join(self.tmp.name, "audit.jsonl")
        self.ex = executor.Executor(send=self.editor.send, audit_path=self.audit, post=self.editor.post,
                                    run_update=self.editor.run_update, answer=self.editor.answer)

    def tearDown(self):
        self.tmp.cleanup()

    def audit_rows(self):
        with open(self.audit, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    # ---- 1. classify ----------------------------------------------------
    def test_classify_tiers(self):
        self.assertEqual(executor.classify(QUERY), "query")
        self.assertEqual(executor.classify(SPAWN), "mutate")
        self.assertEqual(executor.classify("import unreal\nunreal.EditorLevelLibrary.destroy_actor(a)"), "mutate")
        self.assertEqual(executor.classify("import unreal\nunreal.AgentBridgeBPLibrary.override_inherited_component_property("
                                           "bp, 'Mesh', 'StaticMesh', '/Engine/BasicShapes/Cube.Cube')"), "mutate")
        self.assertEqual(executor.classify(DELETE_ASSET), "destructive")
        self.assertEqual(executor.classify("import unreal\nunreal.EditorLevelLibrary.save_current_level()"), "destructive")

    def test_classify_highest_tier_wins(self):
        self.assertEqual(executor.classify(SPAWN + DELETE_ASSET), "destructive")

    @unittest.expectedFailure
    def test_classify_attribute_assignment_is_mutate(self):
        """Known gap (recorded 2026-09-08): writes that use no keyword from tiers.json
        are classified as query, so they get no PARTIAL STATE snapshot."""
        self.assertEqual(executor.classify("import unreal\na.tags.append('x')\nc.intensity = 5000\n"), "mutate")

    # ---- 2. dedupe -----------------------------------------------------
    def test_same_op_id_executes_once(self):
        r1 = self.ex.run(SPAWN, op_id="spawn_a")
        r2 = self.ex.run(SPAWN, op_id="spawn_a")
        self.assertEqual(len(self.editor.sent), 1, "second call must not reach the editor")
        self.assertTrue(r1["success"] and r2["success"])
        self.assertIn("duplicate op_id", r2["note"])
        self.assertEqual(r2["output"], r1["output"])

    def test_different_op_ids_execute_separately(self):
        self.ex.run(SPAWN, op_id="spawn_a")
        self.ex.run(SPAWN, op_id="spawn_b")
        self.assertEqual(len(self.editor.sent), 2)

    def test_failed_op_id_is_retryable(self):
        calls = {"n": 0}

        def flaky(script):
            calls["n"] += 1
            if calls["n"] == 1:
                return {"success": False, "output": [], "error": "Traceback: boom"}
            return {"success": True, "output": ["ok"], "error": ""}
        self.editor.on_script = flaky
        r1 = self.ex.run(SPAWN, op_id="spawn_a")
        r2 = self.ex.run(SPAWN, op_id="spawn_a")
        self.assertFalse(r1["success"])
        self.assertTrue(r2["success"])
        self.assertEqual(len(self.editor.sent), 2, "a failed op_id must be re-executable")

    def test_partial_op_id_is_not_reexecuted(self):
        """The crash-then-rerun case: the script created an actor, then threw.
        Resending the same op_id must not spawn again."""
        def spawn_then_crash(script):
            self.editor.spawn("PointLight_9")
            return {"success": False, "output": [], "error": "Traceback: no attribute 'intensity'"}
        self.editor.on_script = spawn_then_crash
        r1 = self.ex.run(SPAWN, op_id="spawn_a")
        r2 = self.ex.run(SPAWN, op_id="spawn_a")
        self.assertEqual(len(self.editor.sent), 1, "an op_id that already created actors must not run again")
        self.assertFalse(r1["success"] or r2["success"])
        self.assertIn("already ran part-way", r2["note"])
        self.assertIn("PointLight_9", r2["note"])
        self.assertEqual(r2["created_before_error"], ["PointLight_9"])
        self.assertEqual([r["deduped"] for r in self.audit_rows()], [False, True])

    def test_partial_state_covers_assets_and_removed_actors(self):
        """2026-09-11 (eval findings item 7): a script that created a Blueprint, populated and compiled
        it, then failed at the save, read "before creating anything" and the agent created the
        Blueprint again. The diff now covers assets created and actors removed, the note names them,
        and the op_id is protected from a blind re-run like an actor-creating one."""
        def create_asset_then_crash(script):
            self.editor.assets.add("/Game/Gen/BP_Lamp.BP_Lamp")
            return {"success": False, "output": [], "error": "SaveRefused: already exists on disk"}
        self.editor.on_script = create_asset_then_crash
        r1 = self.ex.run("import unreal\nunreal.AgentBridgeBPLibrary.create_blueprint_asset('/Game/Gen', 'BP_Lamp', 'Actor')\n", op_id="bp")
        self.assertIn("PARTIAL STATE", r1["note"])
        self.assertIn("/Game/Gen/BP_Lamp.BP_Lamp", r1["note"])
        self.assertIn("load them by path", r1["note"])
        self.assertEqual(r1["assets_before_error"], ["/Game/Gen/BP_Lamp.BP_Lamp"])
        self.assertNotIn("created_before_error", r1)
        r2 = self.ex.run("import unreal\n# same op_id again\nunreal.AgentBridgeBPLibrary.create_blueprint_asset('/Game/Gen', 'BP_Lamp', 'Actor')\n", op_id="bp")
        self.assertEqual(len(self.editor.sent), 1, "an op_id that already created an asset must not run again")
        self.assertIn("already ran part-way and created: /Game/Gen/BP_Lamp.BP_Lamp", r2["note"])

        def destroy_then_crash(script):
            self.editor.actors.discard("SkyLight_0")
            return {"success": False, "output": [], "error": "Traceback: boom"}
        self.editor.on_script = destroy_then_crash
        r3 = self.ex.run("import unreal\nunreal.get_editor_subsystem(unreal.EditorActorSubsystem).destroy_actor(a)\n", op_id="moon")
        self.assertIn("PARTIAL STATE", r3["note"])
        self.assertIn("ALREADY removed from the scene: SkyLight_0", r3["note"])
        self.assertIn("Do not try to destroy them again: treat them as gone", r3["note"])
        self.assertNotIn("Do NOT create them again", r3["note"], "the advice matches the case (2026-09-11)")
        self.assertEqual(r3["removed_before_error"], ["SkyLight_0"])
        r4 = self.ex.run("import unreal\nunreal.get_editor_subsystem(unreal.EditorActorSubsystem).destroy_actor(a)\n", op_id="moon")
        self.assertIn("removed: SkyLight_0", r4["note"])
        self.assertEqual(len(self.editor.sent), 2)

    def test_partial_op_id_new_op_id_still_runs(self):
        self.editor.on_script = lambda s: (self.editor.spawn("PointLight_9"),
                                           {"success": False, "output": [], "error": "boom"})[1]
        self.ex.run(SPAWN, op_id="spawn_a")
        self.editor.on_script = lambda s: {"success": True, "output": ["ok"], "error": ""}
        r = self.ex.run("import unreal\nset_intensity_on_existing()\n", op_id="fix_intensity_a")
        self.assertTrue(r["success"])
        self.assertEqual(len(self.editor.sent), 2, "the continuation under a new op_id runs")

    def test_reset_forgets_partial(self):
        self.editor.on_script = lambda s: (self.editor.spawn("PointLight_9"),
                                           {"success": False, "output": [], "error": "boom"})[1]
        self.ex.run(SPAWN, op_id="spawn_a")
        self.ex.reset()
        self.ex.run(SPAWN, op_id="spawn_a")
        self.assertEqual(len(self.editor.sent), 2)

    def test_dedupe_switch_off(self):
        self.ex.dedupe = False
        self.ex.run(SPAWN, op_id="spawn_a")
        self.ex.run(SPAWN, op_id="spawn_a")
        self.assertEqual(len(self.editor.sent), 2)

    def test_no_op_id_no_dedupe(self):
        self.ex.run(SPAWN)
        self.ex.run(SPAWN)
        self.assertEqual(len(self.editor.sent), 2)

    def test_reset_forgets_seen(self):
        self.ex.run(SPAWN, op_id="spawn_a")
        self.ex.reset()
        self.ex.run(SPAWN, op_id="spawn_a")
        self.assertEqual(len(self.editor.sent), 2)

    # ---- 3. gate -------------------------------------------------------
    def test_destructive_without_confirm_is_not_sent(self):
        r = self.ex.run(DELETE_ASSET, op_id="del")
        self.assertFalse(r["success"])
        self.assertIn("REJECTED", r["error"])
        self.assertEqual(r["note"], "gated")
        self.assertEqual(self.editor.sent, [])

    def test_refusal_names_the_destructive_part(self):
        mixed = SPAWN + "unreal.EditorAssetLibrary.save_asset('/Game/X')\n"
        r = self.ex.run(mixed, op_id="mixed")
        self.assertFalse(r["success"])
        self.assertIn("it contains save_asset", r["error"])
        self.assertIn("Resubmit the script WITHOUT that part", r["error"])
        self.assertEqual(executor.destructive_needles(mixed), ["save_asset"])
        self.assertEqual(executor.destructive_needles(SPAWN), [])

    def test_confirm_flag_is_ignored(self):
        """No confirmation flow exists: confirm=True from a caller changes nothing."""
        r = self.ex.run(DELETE_ASSET, op_id="del", confirm=True)
        self.assertFalse(r["success"])
        self.assertIn("belongs to the user", r["error"])
        self.assertEqual(self.editor.sent, [])

    def test_default_mode_is_deny(self):
        old = os.environ.pop(executor.ENV_CONFIRM, None)
        try:
            self.assertEqual(executor.Executor(send=self.editor.send, audit_path=self.audit, post=self.editor.post, run_update=self.editor.run_update).confirm_mode, "deny")
        finally:
            if old is not None:
                os.environ[executor.ENV_CONFIRM] = old

    def test_boundary_keywords_are_destructive(self):
        for call in ("unreal.EditorLoadingAndSavingUtils.save_map(w, '/Game/X')",
                     "unreal.EditorAssetLibrary.save_loaded_asset(m, False)",
                     "unreal.EditorAssetLibrary.save_asset('/Game/X')",
                     "unreal.EditorAssetLibrary.rename_asset('/Game/X', '/Game/Y')",
                     "unreal.SystemLibrary.execute_console_command(None, 'MAP LOAD')",
                     "unreal.AgentBridgeBPLibrary.undo_transaction()",
                     "unreal.SystemLibrary.begin_transaction('a', 'b', None)"):
            self.assertEqual(executor.classify("import unreal\n" + call), "destructive", call)
        self.assertEqual(executor.classify("import unreal\nunreal.AgentBridgeBPLibrary.create_blueprint_asset('/Game/E', 'BP', 'Actor')"), "mutate",
                         "creating a new asset is additive and stays mutate")
        # Creating a NEW level is additive (decision 2026-09-10); opening an existing one is allowed
        # too since D2 (2026-09-10): announced to the user first, the editor's dialog covers unsaved changes
        for call in ("unreal.EditorLevelLibrary.new_level('/Game/E/EvalMap')",
                     "unreal.EditorLoadingAndSavingUtils.new_blank_map(False)",
                     "unreal.EditorLoadingAndSavingUtils.new_map_from_template('/Game/T', False)",
                     "unreal.EditorLevelLibrary.load_level('/Game/Main')",
                     "unreal.EditorLoadingAndSavingUtils.load_map('/Game/X')"):
            self.assertEqual(executor.classify("import unreal\n" + call), "mutate", call)
        self.assertEqual(executor.classify("import unreal\nunreal.EditorLoadingAndSavingUtils.save_map(w, '/Game/X')"),
                         "destructive", "saves can overwrite: still the user's")
        self.assertEqual(executor.classify("import agent_bridge_assets as aba\naba.save_new(m)"), "mutate",
                         "the agent's own new-asset save is a write: mutate, not query")

    def test_auto_confirm_skips_gate(self):
        ex = executor.Executor(send=self.editor.send, audit_path=self.audit, auto_confirm=True, post=self.editor.post, run_update=self.editor.run_update)
        r = ex.run(DELETE_ASSET, op_id="del")
        self.assertTrue(r["success"])
        self.assertEqual(len(self.editor.sent), 1)

    def test_confirm_mode_deny_rejects_even_with_confirm(self):
        ex = executor.Executor(send=self.editor.send, audit_path=self.audit, confirm_mode="deny", post=self.editor.post, run_update=self.editor.run_update)
        r = ex.run(DELETE_ASSET, op_id="del", confirm=True)
        self.assertFalse(r["success"])
        self.assertEqual(r["note"], "gated")
        self.assertIn("belongs to the user", r["error"])
        self.assertEqual(self.editor.sent, [])
        self.assertTrue(ex.run(SPAWN, op_id="s")["success"], "mutate is unaffected by deny")

    def test_confirm_mode_auto_runs_unasked(self):
        ex = executor.Executor(send=self.editor.send, audit_path=self.audit, confirm_mode="auto", post=self.editor.post, run_update=self.editor.run_update)
        self.assertTrue(ex.run(DELETE_ASSET, op_id="del")["success"])

    def test_confirm_mode_from_environment(self):
        old = os.environ.get(executor.ENV_CONFIRM)
        try:
            os.environ[executor.ENV_CONFIRM] = "deny"
            self.assertEqual(executor.Executor(send=self.editor.send, audit_path=self.audit, post=self.editor.post, run_update=self.editor.run_update).confirm_mode, "deny")
            os.environ[executor.ENV_CONFIRM] = "bogus"
            with self.assertRaises(ValueError):
                executor.Executor(send=self.editor.send, audit_path=self.audit, post=self.editor.post, run_update=self.editor.run_update)
            del os.environ[executor.ENV_CONFIRM]
            self.assertEqual(executor.default_confirm_mode(), "deny")
        finally:
            if old is None:
                os.environ.pop(executor.ENV_CONFIRM, None)
            else:
                os.environ[executor.ENV_CONFIRM] = old

    def test_confirm_text_matches_gate(self):
        """The text the model reads must agree with what the gate does."""
        self.assertEqual(executor.CONFIRM_MODES, ("deny", "auto"))
        for mode in executor.CONFIRM_MODES:
            self.assertFalse(executor.confirm_param_in_schema(mode), "no confirm flag in any mode")
            text = executor.confirm_text(mode)
            self.assertIn("undoable and always allowed", text)
        self.assertIn("belong to the user", executor.confirm_text("deny"))
        self.assertIn("stop and tell the user", executor.confirm_text("deny"))
        self.assertIn("trusted", executor.confirm_text("auto"))
        # D2: the text agrees with tiers.json: levels are announced, not refused; saves stay the user's
        # except the agent's own new assets through save_new
        for mode in executor.CONFIRM_MODES:
            text = executor.confirm_text(mode)
            self.assertIn("load_level", text)
            self.assertIn("tell the user first", text)
            self.assertIn("save_new", text)
            self.assertNotIn("switching to an existing level", text)
        for bogus in ("ask", "bogus"):
            with self.assertRaises(ValueError):
                executor.confirm_text(bogus)

    def test_mutate_needs_no_confirm(self):
        r = self.ex.run(SPAWN, op_id="spawn_a")
        self.assertTrue(r["success"])
        self.assertEqual(r["tier"], "mutate")

    # ---- 4. partial state note (no rollback, by decision) ---------------
    def test_failed_mutate_names_created_actors(self):
        def spawn_then_crash(script):
            self.editor.spawn("PointLight_9")
            return {"success": False, "output": [], "error": "Traceback: no attribute 'intensity'"}
        self.editor.on_script = spawn_then_crash
        r = self.ex.run(SPAWN, op_id="spawn_a")
        self.assertFalse(r["success"])
        self.assertIn("PARTIAL STATE", r["note"])
        self.assertIn("PointLight_9", r["note"])
        self.assertEqual(r["created_before_error"], ["PointLight_9"])
        self.assertIn("PointLight_9", self.editor.actors, "no rollback: the actor stays")

    def test_failed_mutate_without_creation(self):
        self.editor.on_script = lambda s: {"success": False, "output": [], "error": "Traceback: NameError"}
        r = self.ex.run(SPAWN, op_id="spawn_a")
        self.assertIn("failed before creating anything", r["note"])
        self.assertNotIn("created_before_error", r)

    def test_deprecation_warning_is_success_with_warnings_field(self):
        self.editor.on_script = lambda s: {"success": True, "output": [
            "<string>:12: DeprecationWarning: EditorLevelLibrary: Function 'destroy_actor' is deprecated",
            "deleted light2"], "error": ""}
        r = self.ex.run(SPAWN, op_id="spawn_a")
        self.assertTrue(r["success"])
        self.assertEqual(r["output"], ["deleted light2"])
        self.assertEqual(len(r["warnings"]), 1)
        self.assertIn("SUCCEEDED, do not run it again", r["note"])
        r2 = self.ex.run(SPAWN, op_id="spawn_a")
        self.assertIn("duplicate op_id", r2["note"], "a successful op_id with warnings is still deduped")

    def test_no_warning_no_warnings_field(self):
        r = self.ex.run(SPAWN, op_id="spawn_a")
        self.assertNotIn("warnings", r)
        self.assertEqual(r["note"], "")

    # ---- 4b. a script that fails part-way (nobody is asked mid-run) ----
    def _crash_after_spawn(self, script):
        self.editor.spawn("PointLight_9")
        return {"success": False, "output": [], "error": "Traceback: no attribute 'intensity'"}

    def test_partial_failure_continues_without_a_question(self):
        self.editor.on_script = self._crash_after_spawn
        r = self.ex.run(SPAWN, op_id="a")
        self.assertEqual(self.editor.posts, [], "nobody is asked in the middle of a job")
        self.assertEqual(r["created_before_error"], ["PointLight_9"])
        self.assertIn("go on with the remaining steps", r["note"])
        self.assertIn("cannot proceed without this one", r["note"])
        self.assertIn("Keep or Undo all when the whole job is finished", r["note"])
        self.assertIn("PointLight_9", self.editor.actors, "nothing is undone mid-run")

    # ---- 4c. runs: begin_run / end_run summary ------------------------
    def _spawn_ok(self, name):
        def on(script):
            self.editor.spawn(name)
            return {"success": True, "output": ["ok"], "error": ""}
        return on

    def test_end_of_run_question_undoes_the_whole_run(self):
        self.editor.spawn("Older_1")                 # a real marker: tx1
        self.ex.begin_run("Two lights")
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        self.ex.run(SPAWN, op_id="b")
        s = self.ex.end_run()
        text, options, title, undo_to, run = self.editor.posts[-1]
        self.assertEqual(options, ["Keep", "Undo all"])
        self.assertEqual(title, "Run finished")
        self.assertEqual(undo_to, "tx1", "the plugin undoes above the run's marker on the click")
        self.assertEqual(run, s["id"], "the buttons sit in the run's card")
        self.assertIn("undo the whole run?", text)
        self.assertEqual(s["question"], "q-0001")

    def test_end_of_run_question_off_posts_nothing(self):
        ex = executor.Executor(send=self.editor.send, audit_path=self.audit, post=self.editor.post,
                               run_update=self.editor.run_update, ask_on_end=False)
        ex.begin_run()
        self.editor.on_script = self._spawn_ok("PointLight_1")
        ex.run(SPAWN, op_id="a")
        s = ex.end_run()
        self.assertEqual(self.editor.posts, [])
        self.assertIn("Ctrl+Z 1 time", s["text"], "the count is still told")
        self.assertIn("Ctrl+Z 1 time", self.editor.cards[-1]["summary"], "and shown in the card")

    def test_nothing_to_undo_posts_no_question(self):
        self.ex.begin_run()
        self.editor.on_script = lambda s: {"success": True, "output": ["3"], "error": ""}
        self.ex.run(QUERY, op_id="q")
        s = self.ex.end_run()
        self.assertEqual(self.editor.posts, [])
        self.assertIsNone(s["question"])
        self.assertEqual(self.editor.cards[-1]["state"], "finished")

    def test_marker_gone_posts_no_question(self):
        self.editor.spawn("Older_1")
        self.ex.begin_run()
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        self.editor.stack = [("txZ", "Something")]   # history reset: an undo-all would hit someone else's history
        s = self.ex.end_run()
        self.assertEqual(self.editor.posts, [])
        self.assertIn("reset or trimmed", s["text"])

    # ---- 4e. the run's card: title, steps, statuses --------------------
    def test_begin_run_makes_no_card_until_something_happens(self):
        self.ex.begin_run("Spawn three point lights along X")
        self.assertEqual(self.editor.cards, [], "a chat-only turn leaves no card")
        s = self.ex.end_run()
        self.assertEqual(self.editor.cards, [])
        self.assertFalse(s["card"])
        self.assertEqual(self.editor.posts, [])

    def test_first_script_makes_the_card(self):
        self.ex.begin_run("Spawn three point lights along X")
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        card = self.editor.cards[0]
        self.assertTrue(card["id"].startswith("r-"))
        self.assertEqual((card["state"], card["title"], card["steps"]), ("running", "", []))
        self.assertEqual(card["label"], "Spawn three point lights along X")
        self.assertTrue(self.ex.end_run()["card"])

    def test_question_keeps_the_run_open_and_the_answer_continues_it(self):
        self.ex.begin_run("Two lights, then maybe a colour")
        self.ex.set_plan("Two lights", ["first light", "second light", "a colour"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=[1, 2])            # both lights in one script, listed
        run_id = self.editor.cards[-1]["id"]
        self.assertEqual(self.ex.wait_for_user("Both lights are in. Which colour do you want?"), run_id)
        card = self.editor.cards[-1]
        self.assertEqual(card["state"], "waiting")
        self.assertIn("Waiting for your answer: Both lights", card["summary"])
        self.ex.resume_run()                                  # the user answered
        self.assertEqual((self.editor.cards[-1]["state"], self.editor.cards[-1]["summary"]), ("running", ""))
        self.ex.set_plan("Two lights", ["first light", "second light", "colour them red"])   # revised: row 3 relabelled
        self.ex.run(SPAWN, op_id="b", step=3)
        s = self.ex.end_run()
        self.assertEqual(s["id"], run_id, "same run, same card")
        self.assertEqual([x["status"] for x in s["steps"]], ["done", "done", "done"])
        self.assertEqual(s["steps"][2]["label"], "colour them red")
        self.assertEqual(self.editor.posts[-1][4], run_id, "the Keep / Undo all buttons sit in that card")

    def test_set_plan_alone_makes_no_card_the_first_script_shows_it_filled(self):
        self.ex.begin_run("make two blueprints and place them")
        self.assertEqual(self.ex.set_plan("Two interactive Blueprints", ["create aaa", "create bbb", "place both"]),
                         "plan set: 3 step(s)")
        self.assertEqual(self.editor.cards, [], "a plan is not a conversation with the editor")
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=1)
        card = self.editor.cards[0]
        self.assertEqual(card["title"], "Two interactive Blueprints")
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["active", "pending", "pending"])

    def test_session_end_finishes_the_card_without_skipping(self):
        self.ex.begin_run("two lights")
        self.ex.set_plan("Two lights", ["first", "second"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=1)
        self.ex.wait_for_user("Which colour for the second one?")
        s = self.ex.end_run("session")
        self.assertEqual([x["status"] for x in s["steps"]], ["done", "pending"], "the user left: not started, not skipped")
        self.assertEqual(self.editor.cards[-1]["state"], "finished")

    def test_next_job_keeps_the_previous_one(self):
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.begin_run("first job")
        self.ex.run(SPAWN, op_id="a")
        s1 = self.ex.end_run()
        self.assertEqual(s1["question"], "q-0001")
        self.ex.begin_run("just a chat turn")
        self.ex.end_run()
        self.assertEqual(self.editor.answers, [], "a chat-only turn does not decide for the user")
        self.ex.begin_run("second job")
        self.ex.run(SPAWN, op_id="b")                     # the first script of the next job
        self.assertEqual(self.editor.answers, [("q-0001", "Keep")], "the previous job's Undo all is over")
        self.ex.end_run()
        self.ex.begin_run("third job")
        self.ex.run(SPAWN, op_id="c")
        self.assertEqual(self.editor.answers[-1], ("q-0002", "Keep"))
        self.assertEqual(len(self.editor.answers), 2, "each open question is answered once")

    def test_cards_carry_the_session_that_owns_them(self):
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.begin_run("two lights")
        self.ex.run(SPAWN, op_id="a")
        self.assertEqual(self.editor.cards[-1]["session"], "", "no session attached (the eval)")
        self.ex.end_run()
        self.ex.session = "s-20260909-020000-1234"
        self.ex.begin_run("two more")
        self.ex.run(SPAWN, op_id="b")
        self.assertEqual(self.editor.cards[-1]["session"], "s-20260909-020000-1234",
                         "the editor finishes this card if that session's connection drops")

    def test_question_before_any_script_makes_no_card(self):
        self.ex.begin_run("impossible thing")
        self.ex.set_plan("Impossible", ["do the impossible"])
        self.ex.wait_for_user("It cannot be done. Do something else?")
        self.assertEqual(self.editor.cards, [])
        self.ex.resume_run()
        self.assertEqual(self.editor.cards, [])
        self.assertFalse(self.ex.end_run()["card"])

    def test_steps_follow_the_scripts(self):
        self.ex.begin_run()
        self.ex.set_plan("Two lights", ["first light", "second light", "place both"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=1)
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["active", "pending", "pending"])
        self.ex.run(SPAWN, op_id="b", step=2)
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["done", "active", "pending"])
        s = self.ex.end_run()
        statuses = [x["status"] for x in self.editor.cards[-1]["steps"]]
        self.assertEqual(statuses, ["done", "done", "skipped"], "the model ended the run without step 3")
        self.assertEqual(self.editor.cards[-1]["state"], "finished")
        self.assertEqual(s["steps"][2]["status"], "skipped")

    def test_max_steps_leaves_untouched_steps_not_started(self):
        """The loop stopped the model (budget, or a repeated call): untouched steps are
        not the model's choice, so they stay "not started", not "skipped"."""
        for reason in ("max_steps", "repeat"):
            self.ex.begin_run()
            self.ex.set_plan("Two lights", ["first light", "second light"])
            self.editor.on_script = self._spawn_ok("PointLight_1")
            self.ex.run(SPAWN, op_id="a", step=1)
            self.ex.end_run(reason)
            self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["done", "pending"], reason)

    def test_retry_shows_the_attempt_and_failure_marks_the_step(self):
        self.ex.begin_run()
        self.ex.set_plan("One light", ["the light", "its colour"])
        self.editor.on_script = lambda s: {"success": False, "output": [], "error": "Traceback: boom"}
        self.ex.run(SPAWN, op_id="a", step=1)
        self.ex.run(SPAWN, op_id="a", step=1)             # retry
        step = self.editor.cards[-1]["steps"][0]
        self.assertEqual((step["status"], step["attempt"]), ("active", 2))
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a2", step=1)            # third try succeeds
        self.ex.run(SPAWN, op_id="c", step=2)
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["done", "active"])
        self.assertEqual(self.editor.cards[-1]["steps"][0]["attempt"], 3)
        self.editor.on_script = lambda s: {"success": False, "output": [], "error": "Traceback: boom"}
        self.ex.run(SPAWN, op_id="d", step=2)
        self.ex.end_run()
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["done", "failed"])

    def test_untagged_script_runs_and_updates_no_row(self):
        """Until 2026-09-10 the plan contract refused an untagged script before it ran; now it runs,
        no row changes, and the note says so (the card is information, not a gate)."""
        self.ex.begin_run()
        self.ex.set_plan("One light", ["the light", "its colour"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        r = self.ex.run(SPAWN, op_id="a")                 # no step given
        self.assertTrue(r["success"])
        self.assertIn("untagged", r["note"])
        self.assertEqual(self.editor.sent, [SPAWN], "the script reached the editor")
        self.assertEqual(r["plan"], [{"step": 1, "label": "the light", "status": "pending"},
                                     {"step": 2, "label": "its colour", "status": "pending"}])
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["pending", "pending"])

    def test_unreachable_editor_is_a_failed_result_not_an_exception(self):
        """The bridge down (editor closed) must reach the model as a failed result and mark the step failed."""
        self.ex.begin_run()
        self.ex.set_plan("One light", ["the light"])

        def down(script):
            raise OSError("[WinError 10061] No connection could be made")
        self.editor.on_script = down
        r = self.ex.run(SPAWN, op_id="a", step=1)
        self.assertFalse(r["success"])
        self.assertIn("cannot reach the editor", r["error"])
        self.assertIn("1. the light (failed: retry it", self.ex.finish_check())

    def test_read_only_script_runs_when_tagged(self):
        """D3 (2026-09-10): the "no unreal. call" check is gone; a script that only reads a file or
        introspects a helper module runs. A missing or out-of-plan tag is an advisory note, never a
        refusal (the plan stopped being a gate on 2026-09-10)."""
        self.ex.begin_run()
        self.ex.set_plan("Lights", ["read the recipe", "the light"])
        self.editor.on_script = lambda s: {"success": True, "output": ["# Recipe"], "error": ""}
        r = self.ex.run("print(open('recipe.md').read())\n", op_id="read", step=1)
        self.assertTrue(r["success"])
        self.assertEqual(r["note"], "")
        r = self.ex.run("print('hello')\n", op_id="untagged")
        self.assertTrue(r["success"])
        self.assertIn("untagged", r["note"])
        r = self.ex.run("print('hello')\n", op_id="outside", step=9)
        self.assertTrue(r["success"])
        self.assertIn("step 9 is not in the plan", r["note"])
        self.assertEqual(len(self.editor.sent), 3, "every script reached the editor")
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["active", "pending"],
                         "only the tagged script moved a row")

    def test_older_callers_may_still_send_dict_steps(self):
        """An {"label", "op"} step from the 2026-09-09 tool schema is accepted as its label; the op is ignored."""
        self.ex.begin_run()
        self.assertEqual(self.ex.set_plan("Lights", [{"label": "first", "op": "todo"}, {"label": "banana", "op": "skip"}]),
                         "plan set: 2 step(s)")
        self.assertEqual([s["label"] for s in self.ex.plan_state()], ["first", "banana"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        r = self.ex.run(SPAWN, op_id="x", step=2)                  # any step can be worked on
        self.assertTrue(r["success"])
        self.assertEqual(self.editor.cards[-1]["steps"][1]["status"], "active")

    def test_finish_check_lists_open_rows_once_then_accepts(self):
        """finish is the model's decision. The first finish with open rows returns them (a failed step,
        a step not started); the second is accepted as it is and the card shows the rows as they are.
        The 2026-09-09 contract refused every time and looped a weak model for twelve turns."""
        self.ex.begin_run()
        self.ex.set_plan("Lights", ["first", "banana", "second"])
        self.assertIn("1. first (not started)", self.ex.unresolved()[0])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=1)
        self.editor.on_script = lambda s: {"success": False, "output": [], "error": "Traceback: boom"}
        self.ex.run(SPAWN, op_id="b", step=3)
        first = self.ex.finish_check()
        self.assertIn("2. banana (not started)", first)
        self.assertIn("3. second (failed: retry it", first)
        self.assertIn("a second finish is accepted", first)
        self.assertFalse(self.ex.plan_complete())
        self.assertIsNone(self.ex.finish_check(), "the second finish is accepted whatever the rows say")
        s = self.ex.end_run()
        self.assertEqual([x["status"] for x in s["steps"]], ["done", "skipped", "failed"],
                         "the card keeps the honest result: not started reads skipped, tried reads failed")
        self.assertNotIn("op", s["steps"][0])

    def test_finish_check_is_per_run(self):
        self.ex.begin_run()
        self.ex.set_plan("Lights", ["first"])
        self.assertIsNotNone(self.ex.finish_check())
        self.assertIsNone(self.ex.finish_check())
        self.ex.end_run()
        self.ex.begin_run()
        self.ex.set_plan("Lights", ["first"])
        self.assertIsNotNone(self.ex.finish_check(), "a new run gets its own one diff")

    def test_plan_revision_keeps_rows_that_ran(self):
        """D4b: rows are identified by their label. The same label reuses the row that ran (its op may
        change); a renamed step is a new step, and the row that ran is kept at the end unchanged."""
        self.ex.begin_run()
        self.ex.set_plan("One light", ["the light", "its colour", "its shadow"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=1)
        self.ex.set_plan("One light", [" the light ", "colour and radius"])   # same label, trimmed
        steps = self.editor.cards[-1]["steps"]
        self.assertEqual([s["label"] for s in steps], ["the light", "colour and radius"])
        self.assertEqual(steps[0]["status"], "active")
        self.ex.set_plan("One light", ["THE LIGHT", "colour and radius"])    # renamed: a new step
        steps = self.editor.cards[-1]["steps"]
        self.assertEqual([s["label"] for s in steps], ["THE LIGHT", "colour and radius", "the light"])
        self.assertEqual([s["status"] for s in steps], ["pending", "pending", "active"])

    # ---- 4f. contract repairs (D4, 2026-09-10) ---------------------------
    def test_empty_plan_is_refused_and_leaves_the_plan_alone(self):
        """S1: set_plan(title, []) used to wipe the rows, failed ones included, and disable the contract."""
        self.ex.begin_run()
        self.ex.set_plan("Lights", ["first", "second"])
        self.editor.on_script = lambda s: {"success": False, "output": [], "error": "Traceback: boom"}
        self.ex.run(SPAWN, op_id="a", step=1)
        for empty in ([], None, ["", "  "], [{"label": ""}]):
            answer = self.ex.set_plan("Wiped", empty)
            self.assertFalse(answer.startswith("plan set"), answer)
            self.assertIn("at least one step", answer)
        self.assertEqual([s["label"] for s in self.ex.plan_state()], ["first", "second"])
        self.assertEqual(self.editor.cards[-1]["title"], "Lights", "the title is untouched too")
        self.assertIn("1. first (failed", self.ex.finish_check())
        self.assertFalse(self.ex.plan_complete())

    def test_replan_cannot_erase_a_failed_or_handed_over_row(self):
        """S2: a shorter or reordered list must not credit one step's result to another, and a row
        that ran (failed, done, waiting) survives every re-plan, appended at the end."""
        self.ex.begin_run()
        self.ex.set_plan("Job", ["a", "b", "c"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="1", step=1)
        self.editor.on_script = lambda s: {"success": False, "output": [], "error": "Traceback: boom"}
        self.ex.run(SPAWN, op_id="2", step=2)
        self.ex.run(DELETE_ASSET, op_id="3", step=3)         # handed to the user: waiting
        # dropping b and c and inserting a new step before a
        self.assertTrue(self.ex.set_plan("Job", ["zero", "a"]).startswith("plan set"))
        state = self.ex.plan_state()
        self.assertEqual([s["label"] for s in state], ["zero", "a", "b", "c"])
        self.assertEqual([s["status"] for s in state], ["pending", "done", "failed", "waiting"])
        gaps = self.ex.finish_check()
        self.assertIn("3. b (failed", gaps)
        self.assertIn("4. c (handed to the user", gaps)
        # the same labels in a new order keep their own results; a duplicate label is a new row
        self.ex.set_plan("Job", ["c", "b", "a", "a"])
        state = self.ex.plan_state()
        self.assertEqual([(s["label"], s["status"]) for s in state],
                         [("c", "waiting"), ("b", "failed"), ("a", "done"), ("a", "pending")],
                         "the pending 'zero' row is not kept: only rows that ran are appended")

    def test_replan_remaps_the_step_in_progress_by_identity(self):
        """The active row keeps being the active row wherever the re-plan puts it."""
        self.ex.begin_run()
        self.ex.set_plan("Job", ["a", "b", "c"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="1", step=[2, 3])
        self.ex.set_plan("Job", ["c", "new", "b"])
        steps = self.editor.cards[-1]["steps"]
        self.assertEqual([(s["label"], s["status"]) for s in steps],
                         [("c", "active"), ("new", "pending"), ("b", "active")])
        self.assertEqual(sorted(self.ex._run["current"]), [0, 2])
        self.ex.run(SPAWN, op_id="2", step=2)                    # closes c and b as done, opens "new"
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["done", "active", "done"])

    def test_handover_settles_only_once_the_user_was_asked(self):
        """S3, the cheat from the review: a failed step re-tagged with a script that merely contains
        a destructive keyword must not let finish pass without ask_user."""
        self.ex.begin_run()
        self.ex.set_plan("Job", ["the light", "its colour"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="1", step=1)
        self.editor.on_script = lambda s: {"success": False, "output": [], "error": "Traceback: boom"}
        self.ex.run(SPAWN, op_id="2", step=2)
        self.assertIn("2. its colour (failed", "; ".join(self.ex.unresolved()))
        r = self.ex.run("import unreal\n# unreal.EditorAssetLibrary.save_asset('/Game/X')\n", op_id="cheat", step=2)
        self.assertEqual(r["note"], "gated")
        self.assertEqual(self.editor.cards[-1]["steps"][1]["status"], "waiting")
        gaps = self.ex.finish_check()
        self.assertIsNotNone(gaps, "a handover the user never heard about does not settle the row")
        self.assertIn("2. its colour (handed to the user: tell them what to do with ask_user (MCP: unreal_wait_user))", gaps)
        self.assertFalse(self.ex.plan_complete())
        self.ex.wait_for_user("Please save /Game/X yourself (Ctrl+S), then tell me.")
        self.assertEqual(self.ex.unresolved(), [], "asked: the handover is settled")
        self.assertTrue(self.ex.plan_complete())
        self.ex.resume_run()
        self.assertTrue(self.ex.plan_complete(), "asked once is enough; the user's answer continues the run")
        s = self.ex.end_run()
        self.assertEqual([x["status"] for x in s["steps"]], ["done", "waiting"])

    def test_handover_asked_is_reset_by_a_new_handover(self):
        self.ex.begin_run()
        self.ex.set_plan("Job", ["save it"])
        self.ex.run(DELETE_ASSET, op_id="1", step=1)
        self.ex.wait_for_user("Delete /Game/Nope yourself.")
        self.assertTrue(self.ex.plan_complete())
        self.ex.resume_run()
        self.ex.run(DELETE_ASSET, op_id="2", step=1)         # handed over again after the answer
        self.assertIn("handed to the user", "; ".join(self.ex.unresolved()))

    # ---- 4g. isolation (D1, 2026-09-10) ----------------------------------
    def test_agent_scripts_are_wrapped_internal_ones_are_not(self):
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.begin_run()
        self.ex.run(SPAWN, op_id="a")
        self.ex.run(QUERY, op_id="q")
        self.ex.end_run()
        self.assertEqual(self.editor.sent, [SPAWN, QUERY], "the original text is what the tests see")
        for wire, original in zip(self.editor.wire, (SPAWN, QUERY)):
            self.assertTrue(wire.startswith(executor.ISOLATED))
            self.assertIn(repr(original), wire)
            self.assertIn("compile(_agentbridge_src, \"<agent script>\", \"exec\")", wire)
            self.assertIn("_agentbridge_ns.clear()", wire)
            self.assertIn("_agentbridge_gc.collect()", wire)
            self.assertEqual(executor.unwrap(wire), original)
        for script in (executor.SNAPSHOT_ACTORS, executor.MARKER_SCRIPT, executor.ASSETS_SCRIPT, executor.above_script("x")):
            self.assertEqual(executor.isolate(script), script, "bookkeeping scripts go as they are")
            self.assertEqual(executor.unwrap(script), script)
        rows = self.audit_rows()
        self.assertEqual([r["tier"] for r in rows], ["mutate", "query"], "classification saw the original script")

    def test_wrapper_keeps_the_agents_line_numbers_and_clears_names(self):
        """Simulates the editor: the wrapped text is executed for real in one shared namespace,
        like the plugin's __main__. A traceback names the agent's own line; a name bound by one
        script is gone for the next one."""
        shared = {"__name__": "__main__"}

        def editor_exec(wire):
            try:
                exec(compile(wire, "<string>", "exec"), shared)
                return {"success": True, "output": [], "error": ""}
            except Exception:
                return {"success": False, "output": [], "error": traceback.format_exc()}
        holder = "w = object()\nkept = 1\n"
        self.assertTrue(editor_exec(executor.isolate(holder))["success"])
        self.assertNotIn("w", shared)
        seen = []
        shared["_agentbridge_seen"] = seen
        r = editor_exec(executor.isolate("if __name__ == '__main__':\n    _agentbridge_seen.append(__name__)\n"))
        self.assertFalse(r["success"], "the fresh namespace does not see the plugin's globals")
        self.assertIn("NameError", r["error"])
        r = editor_exec(executor.isolate("if __name__ != '__main__':\n    raise RuntimeError(__name__)\n"))
        self.assertTrue(r["success"], "the script still sees __name__ == '__main__', as before isolation: " + r["error"])
        del shared["_agentbridge_seen"]
        self.assertNotIn("kept", shared)
        self.assertNotIn("_agentbridge_ns", shared, "the wrapper's own names are gone too")
        r = editor_exec(executor.isolate("print(kept)\n"))
        self.assertFalse(r["success"])
        self.assertIn("NameError", r["error"], "script-level names do not survive into the next script")
        r = editor_exec(executor.isolate("a = 1\nb = 2\nraise ValueError('at line three')\n"))
        self.assertIn('File "<agent script>", line 3', r["error"])
        self.assertIn("at line three", r["error"])
        r = editor_exec(executor.isolate("x = 1\n\ndef f():\n    return 1 / 0\n\nf()\n"))
        self.assertIn('File "<agent script>", line 6', r["error"])
        self.assertIn('File "<agent script>", line 4', r["error"])
        # the error travels through the executor unchanged
        self.editor.on_script = lambda s: editor_exec(executor.isolate(s))
        r = self.ex.run("a = 1\nraise ValueError('two')\n", op_id="e")
        self.assertIn('File "<agent script>", line 2', r["error"])

    # ---- 4h. the marker, Ctrl+C, capped lists (m6, m8, 3.7) --------------
    def test_marker_is_taken_with_the_first_script_not_at_begin_run(self):
        """m6: between begin_run and the first script the user may click the previous job's Undo all;
        that undo is not this run's."""
        self.editor.spawn("Older_1")
        self.ex.begin_run("a light")
        self.assertIsNone(self.ex._run["marker"])
        self.editor.spawn("Older_2")                   # the user's own edit before the agent's first script
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        self.assertEqual(self.ex._run["marker"], "tx2", "taken when the card appeared")
        s = self.ex.end_run()
        self.assertEqual(s["undo_steps"], 1)
        self.assertFalse(s["user_edits"], "the edit before the first script is not inside the run")
        self.assertEqual(self.editor.posts[-1][3], "tx2")

    def test_gated_first_script_still_takes_the_marker(self):
        self.ex.begin_run()
        self.ex.run(DELETE_ASSET, op_id="d")           # refused, but the card exists now
        self.assertEqual(self.ex._run["marker"], "")
        self.assertTrue(self.ex._run["visible"])

    def test_keyboard_interrupt_marks_the_steps_interrupted(self):
        self.ex.begin_run()
        self.ex.set_plan("Job", ["a", "b"])

        def ctrl_c(script):
            raise KeyboardInterrupt()
        self.editor.on_script = ctrl_c
        with self.assertRaises(KeyboardInterrupt):
            self.ex.run(SPAWN, op_id="a", step=[1, 2])
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["interrupted", "interrupted"])
        self.assertEqual(self.ex._run["current"], [])
        self.assertIn("1. a (interrupted: retry it", self.ex.finish_check())
        s = self.ex.end_run("session")
        self.assertEqual([x["status"] for x in s["steps"]], ["interrupted", "interrupted"])

    def test_summary_lists_are_capped_with_counts(self):
        self.ex.begin_run()
        names = [f"Cube_{i}" for i in range(100)]

        def many(script):
            for n in names:
                self.editor.spawn(n)
            self.editor.actors.discard("Floor")
            self.editor.actors.discard("SkyLight_0")
            for i in range(50):
                self.editor.assets.add(f"/Game/Gen/BP_{i:03d}.BP_{i:03d}")
            return {"success": True, "output": ["ok"], "error": ""}
        self.editor.on_script = many
        self.ex.run(SPAWN, op_id="a")
        s = self.ex.end_run()
        self.assertEqual(len(s["created"]), executor.SUMMARY_MAX_LIST)
        self.assertEqual(s["created_count"], 100)
        self.assertEqual(s["created"], sorted(names)[:40])
        self.assertEqual((s["removed"], s["removed_count"]), (["Floor", "SkyLight_0"], 2))
        self.assertEqual((len(s["new_assets"]), s["new_assets_count"]), (40, 50))
        self.assertIn("(+88 more)", s["text"], "the card text still counts everything")
        self.assertIn("(+38 more)", s["text"])
        self.assertEqual(executor.Executor.summary_text(s), s["text"], "re-rendering the capped dict gives the same text")
        self.assertLess(len(json.dumps(s)), 6000)

    def test_card_summary_has_no_duration_or_label_lines(self):
        self.ex.begin_run("Spawn one light please")
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        self.ex.end_run()
        card = self.editor.cards[-1]
        self.assertEqual(card["duration_s"], round(card["duration_s"], 1))
        self.assertNotIn("Run finished", card["summary"])
        self.assertNotIn("Spawn one light please", card["summary"])
        self.assertIn("Ctrl+Z 1 time", card["summary"])

    def test_one_script_for_several_steps_lists_them(self):
        self.ex.begin_run()
        self.ex.set_plan("Two lights", ["first light", "second light", "colour both"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=[1, 2])        # one script did steps 1 and 2 and says so
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["active", "active", "pending"])
        self.ex.end_run()
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["done", "done", "skipped"])

    def test_nothing_is_inferred_about_unlisted_steps(self):
        """The user said 'skip banana': the model did steps 1 and 3; step 2 must not read finished."""
        self.ex.begin_run()
        self.ex.set_plan("Two lights", ["first light", "banana", "second light"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=1)
        self.ex.run(SPAWN, op_id="b", step=3)
        s = self.ex.end_run()
        self.assertEqual([x["status"] for x in s["steps"]], ["done", "skipped", "done"])

    def test_failed_combined_script_marks_all_its_steps_failed(self):
        self.ex.begin_run()
        self.ex.set_plan("Two lights", ["first light", "second light"])
        self.editor.on_script = lambda s: {"success": False, "output": [], "error": "Traceback: boom"}
        self.ex.run(SPAWN, op_id="a", step=[1, 2])
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["active", "active"])
        self.ex.end_run()
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["failed", "failed"])

    def test_handed_over_step_reads_waiting_for_you(self):
        self.ex.begin_run()
        self.ex.set_plan("Light then save", ["spawn the light", "save the level"])
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=1)
        self.ex.run(DELETE_ASSET, op_id="s", step=2)      # refused by the gate: the user's own action
        self.assertEqual([s["status"] for s in self.editor.cards[-1]["steps"]], ["done", "waiting"])
        s = self.ex.end_run()
        self.assertEqual([x["status"] for x in s["steps"]], ["done", "waiting"], "a handover is not 'skipped'")
        self.assertEqual(s["gated"], 1)

    def test_no_plan_no_rows(self):
        self.ex.begin_run("just do it")
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a", step=3)             # a step number without a plan is ignored
        self.ex.end_run()
        self.assertEqual(self.editor.cards[-1]["steps"], [])

    def test_run_summary_counts_created_actors_and_undo_steps(self):
        self.ex.begin_run("Spawn two lights")
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        self.editor.on_script = lambda s: {"success": True, "output": ["3"], "error": ""}
        self.ex.run(QUERY, op_id="q")
        self.editor.on_script = self._crash_after_spawn          # PointLight_9, then an error
        self.ex.run(SPAWN, op_id="b")
        s = self.ex.end_run()
        self.assertEqual((s["scripts"], s["ok"], s["failed"]), (3, 2, 1))
        self.assertEqual(s["partial"], ["b"])
        self.assertEqual(s["created"], ["PointLight_1", "PointLight_9"])
        self.assertEqual(s["undo_steps"], 2)
        self.assertFalse(s["user_edits"])
        self.assertEqual(len(self.editor.posts), 1)
        text, options, title, undo_to, run = self.editor.posts[0]
        self.assertEqual(title, "Run finished")
        self.assertEqual(run, s["id"])
        text = s["text"]                                  # the facts live in the summary text and the card
        self.assertEqual(options, ["Keep", "Undo all"])
        self.assertEqual(undo_to, "", "the stack was empty at begin_run: the empty marker counts everything")
        self.assertIn("Spawn two lights", text)
        self.assertIn("Ctrl+Z 2 time", text)
        self.assertIn("PointLight_9", text)
        self.assertIn("1 script(s) failed part-way", text)
        self.assertNotIn(": b", text, "op_ids are the agent's, not the user's")

    # ---- 4d. honesty under failure (review 2026-09-09) ----------------
    def test_blocked_result_is_not_a_retry_hint(self):
        self.ex.begin_run()
        self.editor.on_script = lambda s: {"success": False, "output": [], "job": "j-0009", "blocked": True,
                                           "error": "BLOCKED: the editor has been showing a modal window"}
        r = self.ex.run(SPAWN, op_id="a")
        self.assertTrue(r.get("unfinished"))
        self.assertNotIn("resend", r["note"])
        self.assertNotIn("created_before_error", r)
        r2 = self.ex.run(SPAWN, op_id="a")          # a blind re-run of a script that may still be running
        self.assertEqual(len(self.editor.sent), 1)
        self.assertIn("still running", r2["note"])
        self.assertIn("send this op_id again", r2["note"])
        self.assertIn("j-0009", r2["note"])
        s = self.ex.end_run()
        self.assertEqual((s["unfinished"], s["failed"]), (1, 0))
        self.assertIn("still running or blocked", s["text"])

    def test_blocked_job_is_reconciled_when_the_editor_finished_it(self):
        """2026-09-11: a script that came back BLOCKED (a dialog) finished in the editor once the user
        closed the dialog, but nothing looked again, so end_run counted it as still running. Now the
        same op_id resent returns the real result, and end_run asks the editor before counting."""
        jobs = {"j-0009": {"state": "running"}}
        results = {"j-0009": {"success": True, "output": ["imported 7 meshes"], "error": "", "job": "j-0009"}}
        self.ex._status = lambda job: jobs.get(job, {"state": "unknown"})
        self.ex._result = lambda job: results[job]
        self.ex.begin_run()
        self.ex.set_plan("Import", ["import the houses", "assign materials"])
        self.editor.on_script = lambda s: {"success": False, "output": [], "job": "j-0009", "blocked": True,
                                           "error": "BLOCKED: the editor has been showing a modal window"}
        r = self.ex.run(SPAWN, op_id="import", step=1)
        self.assertTrue(r.get("unfinished"))
        self.assertEqual(self.ex._run["unfinished"], 1)
        # still running: the resend is refused as before
        r2 = self.ex.run(SPAWN, op_id="import", step=1)
        self.assertIn("still running", r2["note"])
        # the dialog was closed and the job finished: the resend brings the real result, nothing re-executed
        jobs["j-0009"] = {"state": "done"}
        r3 = self.ex.run(SPAWN, op_id="import", step=1)
        self.assertEqual(len(self.editor.sent), 1)
        self.assertTrue(r3["success"])
        self.assertIn("has finished in the editor", r3["note"])
        self.assertEqual(r3["output"], ["imported 7 meshes"])
        self.assertEqual((self.ex._run["unfinished"], self.ex._run["ok"]), (0, 1))
        self.assertEqual(self.ex.plan_state()[0]["status"], "done")
        s = self.ex.end_run()
        self.assertEqual((s["unfinished"], s["ok"], s["failed"]), (0, 1, 0))
        self.assertNotIn("still running or blocked", s["text"])
        self.assertEqual([x["status"] for x in s["steps"]], ["done", "skipped"])

    def test_end_run_reconciles_a_blocked_job_without_a_resend(self):
        jobs = {"j-0010": {"state": "running"}}
        self.ex._status = lambda job: jobs.get(job, {"state": "unknown"})
        self.ex._result = lambda job: {"success": False, "output": [], "error": "Traceback: import failed", "job": job}
        self.ex.begin_run()
        self.ex.set_plan("Import", ["import the houses"])
        self.editor.on_script = lambda s: {"success": False, "output": [], "job": "j-0010", "blocked": True,
                                           "error": "BLOCKED: the editor has been showing a modal window"}
        self.ex.run(SPAWN, op_id="import", step=1)
        jobs["j-0010"] = {"state": "done"}          # closed by the user; the script then failed
        first = self.ex.finish_check()               # the first finish reconciles before it lists the rows
        self.assertIn("1. import the houses (failed", first)
        self.assertEqual((self.ex._run["unfinished"], self.ex._run["failed"]), (0, 1))
        s = self.ex.end_run()
        self.assertEqual((s["unfinished"], s["ok"], s["failed"]), (0, 0, 1))
        self.assertEqual(s["steps"][0]["status"], "failed")
        self.assertNotIn("still running or blocked", s["text"])
        self.assertNotIn("import", self.ex._partial, "a finished job is no longer a partial record")

    def test_snapshot_failure_does_not_mark_the_level_as_created(self):
        self.editor.snapshot_fails = True
        self.editor.on_script = lambda s: {"success": False, "output": [], "error": "Traceback: boom"}
        r = self.ex.run(SPAWN, op_id="a")
        self.assertNotIn("created_before_error", r)
        self.assertIn("could not check the level", r["note"])
        self.assertNotIn("resend with the same op_id", r["note"], "no retry hint when nothing was checked")

    def test_begin_run_twice_closes_the_first(self):
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.begin_run("first")
        self.ex.run(SPAWN, op_id="a")
        self.ex.begin_run("second")
        self.ex.run(SPAWN, op_id="b")
        self.ex.end_run()
        finished = [c for c in self.editor.cards if c["state"] == "finished"]
        self.assertEqual([c["label"] for c in finished], ["first", "second"], "both runs got their card closed")

    def test_run_summary_reports_removed_actors(self):
        self.ex.begin_run()

        def destroy(script):
            self.editor.actors.discard("Floor")
            return {"success": True, "output": ["ok"], "error": ""}
        self.editor.on_script = destroy
        self.ex.run(SPAWN, op_id="a")
        s = self.ex.end_run()
        self.assertEqual(s["removed"], ["Floor"])
        self.assertIn("removed Floor", s["text"])

    def test_run_summary_shows_labels_not_internal_names(self):
        self.ex.begin_run()

        def on(script):
            self.editor.spawn("PointLight_8")
            self.editor.labels["PointLight_8"] = "Row_1"
            return {"success": True, "output": ["ok"], "error": ""}
        self.editor.on_script = on
        self.ex.run(SPAWN, op_id="a")
        s = self.ex.end_run()
        self.assertEqual(s["created"], ["Row_1"])
        self.assertIn("created Row_1", s["text"])
        self.assertNotIn("PointLight_8", s["text"])

    def test_partial_note_gives_label_and_name(self):
        def on(script):
            self.editor.spawn("PointLight_8")
            self.editor.labels["PointLight_8"] = "Row_1"
            return {"success": False, "output": [], "error": "Traceback: boom"}
        self.editor.on_script = on
        r = self.ex.run(SPAWN, op_id="a")
        self.assertIn("Row_1 (name PointLight_8)", r["note"])

    def test_banner_is_short_lines(self):
        self.ex.begin_run("Spawn three point lights along X at (0,0,300), (300,0,300) and (600,0,300), "
                          "intensity 3000 each, labels Row_1, Row_2, Row_3.")
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        text = self.ex.end_run()["text"]
        lines = text.splitlines()
        self.assertEqual(lines[0], "Run finished in 0 s.")
        self.assertTrue(lines[1].endswith("..."), "the instruction is truncated to one line")
        self.assertLessEqual(len(lines[1]), 83)
        self.assertNotIn("set_editor_property", text, "no engine caveat in the user's banner")
        self.assertLessEqual(len(lines), 5)

    def test_query_only_run_has_no_ctrl_z_sentence(self):
        self.ex.begin_run()
        self.editor.spawn("UserCube")               # the user edits; the agent only looks
        self.editor.on_script = lambda s: {"success": True, "output": ["3"], "error": ""}
        self.ex.run(QUERY, op_id="q")
        s = self.ex.end_run()
        self.assertNotIn("Ctrl+Z", s["text"])

    def test_run_summary_when_the_history_was_reset(self):
        self.editor.spawn("Older_1")                 # a real marker id (an empty stack gives the empty marker,
        self.ex.begin_run()                          # which means "count everything" and cannot detect a reset)
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        self.editor.stack = [("txZ", "Something")]   # map load or PIE reset the undo buffer
        s = self.ex.end_run()
        self.assertEqual(s["undo_steps"], -1)
        self.assertIn("reset or trimmed", s["text"])
        self.assertNotIn("time(s) returns", s["text"])

    def test_run_summary_marker_taken_on_a_non_empty_stack(self):
        self.editor.spawn("Older_1")
        self.ex.begin_run()
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        self.ex.run(SPAWN, op_id="b")
        s = self.ex.end_run()
        self.assertEqual(s["undo_steps"], 2, "counted above the marker, not the whole stack")

    def test_helper_scripts_are_marked_internal(self):
        for script in (executor.SNAPSHOT_ACTORS, executor.MARKER_SCRIPT,
                       executor.ASSETS_SCRIPT, executor.above_script("abc")):
            self.assertTrue(script.startswith(executor.INTERNAL))

    def test_run_summary_detects_the_users_own_edits(self):
        self.ex.begin_run()
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        self.editor.spawn("UserCube")            # the user edits while the agent thinks
        self.ex.run(SPAWN, op_id="b")
        s = self.ex.end_run()
        self.assertTrue(s["user_edits"])
        self.assertIn("your own edits or selections", s["text"])

    def test_run_summary_user_edit_after_the_last_script(self):
        self.ex.begin_run()
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        self.editor.spawn("UserCube")
        self.assertTrue(self.ex.end_run()["user_edits"])

    def test_run_summary_lists_new_assets(self):
        self.ex.begin_run()

        def on(script):
            self.editor.assets.add("/Game/Demo/BP_New.BP_New")
            return {"success": True, "output": ["ok"], "error": ""}
        self.editor.on_script = on
        self.ex.run(SPAWN, op_id="a")
        s = self.ex.end_run()
        self.assertEqual(s["new_assets"], ["/Game/Demo/BP_New.BP_New"])
        self.assertIn("BP_New", s["text"])

    def test_run_summary_names_only_the_unsaved_assets(self):
        """2026-09-11: the banner said every new asset was unsaved even after save_new had saved them all.
        The editor is asked which package files are missing; only those are named, none means silence."""
        self.ex.begin_run()
        unsaved = ["/Game/Demo/M_InMemory.M_InMemory"]

        def on(script):
            if "UNSAVED" in script:
                return {"success": True, "output": ["UNSAVED " + json.dumps(unsaved)], "error": ""}
            self.editor.assets.update({"/Game/Demo/BP_Saved.BP_Saved", "/Game/Demo/M_InMemory.M_InMemory"})
            return {"success": True, "output": ["ok"], "error": ""}
        self.editor.on_script = on
        self.ex.run(SPAWN, op_id="a")
        s = self.ex.end_run()
        self.assertEqual(s["unsaved_assets"], unsaved)
        self.assertIn("Saved: /Game/Demo/BP_Saved.BP_Saved. Not yet saved (in memory only, lost when the editor closes): "
                      "/Game/Demo/M_InMemory.M_InMemory.", s["text"])
        self.assertNotIn("New assets not saved with save_new", s["text"])
        # everything saved: one short line
        def on_saved(script):
            if "UNSAVED" in script:
                return {"success": True, "output": ["UNSAVED []"], "error": ""}
            self.editor.assets.add("/Game/Demo/BP_Second.BP_Second")
            return {"success": True, "output": ["ok"], "error": ""}
        self.editor.on_script = on_saved
        self.ex.begin_run()
        self.ex.run(SPAWN, op_id="b")
        s = self.ex.end_run()
        self.assertEqual(s["unsaved_assets"], [])
        self.assertIn("All 1 new asset(s) are saved.", s["text"])
        self.assertNotIn("only in memory", s["text"])

    def test_run_summary_counts_handovers(self):
        self.ex.begin_run()
        self.ex.run(DELETE_ASSET, op_id="d")
        s = self.ex.end_run()
        self.assertEqual((s["scripts"], s["gated"], s["failed"]), (1, 1, 0))
        self.assertIn("handed to you", s["text"])

    def test_end_run_without_begin_is_a_noop(self):
        self.assertIsNone(self.ex.end_run())
        self.assertEqual(self.editor.posts, [])

    def test_begin_run_forgets_op_ids(self):
        self.ex.run(SPAWN, op_id="a")
        self.ex.begin_run()
        self.ex.run(SPAWN, op_id="a")
        self.assertEqual(len(self.editor.sent), 2)

    def test_run_summary_without_the_count_door(self):
        self.editor.above_door = False           # older plugin: no undo count, still a summary
        self.ex.begin_run()
        self.editor.on_script = self._spawn_ok("PointLight_1")
        self.ex.run(SPAWN, op_id="a")
        s = self.ex.end_run()
        self.assertIsNone(s["undo_steps"])
        self.assertIn("PointLight_1", s["text"])
        self.assertIn("one by one", s["text"])

    def test_run_summary_survives_a_missing_editor(self):
        def boom(*args, **kwargs):
            raise OSError("no bridge")
        ex = executor.Executor(send=self.editor.send, audit_path=self.audit, post=boom, run_update=boom)
        ex.begin_run()
        s = ex.end_run()
        self.assertIn("Run finished", s["text"])
        self.assertIsNone(s["question"])

    def test_query_skips_actor_snapshot(self):
        seen = []
        original = self.editor.send

        def counting(script, timeout=None):
            seen.append(script)
            return original(script, timeout)
        ex = executor.Executor(send=counting, audit_path=self.audit, post=self.editor.post, run_update=self.editor.run_update)
        ex.run(QUERY, op_id="q")
        self.assertNotIn(executor.SNAPSHOT_ACTORS, seen)
        ex.run(SPAWN, op_id="s")
        self.assertIn(executor.SNAPSHOT_ACTORS, seen, "mutate scripts snapshot actors before running")

    # ---- 5. audit -------------------------------------------------------
    def test_audit_one_line_per_call(self):
        self.ex.run(SPAWN, op_id="spawn_a")
        self.ex.run(SPAWN, op_id="spawn_a")          # deduped
        self.ex.run(DELETE_ASSET, op_id="del")       # gated
        rows = self.audit_rows()
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["deduped"] for r in rows], [False, True, False])
        self.assertEqual([r["tier"] for r in rows], ["mutate", "mutate", "destructive"])
        self.assertEqual(rows[2]["note"], "gated")
        for r in rows:
            self.assertEqual(set(r), {"time", "op_id", "tier", "success", "deduped", "note", "error", "duration_ms"})


if __name__ == "__main__":
    unittest.main()
