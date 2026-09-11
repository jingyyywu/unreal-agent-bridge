# Conventions: Safety Rails

## Complex-edit protocol (multi-asset / large-graph operations)

Triggers -- ANY of: touching more than 2 assets in one task; editing an asset
the agent didn't create this session; interface or function-library changes
that ripple into implementors/callers; adding more than ~15 nodes to an
existing graph.

Protocol, in order:
1. **Discover the blast radius first**: run the analyze_impact recipe
   (AssetRegistry referencers/dependencies, recursive) on the target, THEN
   `get_blueprint_overview` / `dump_graph` on every asset you intend to touch.
   Never edit what you haven't read; never claim a scope you haven't measured.
   This applies to every soft-reference system alike -- interfaces, AnimBPs,
   GameModes, state machines: they're all just packages referencing packages.
2. **Plan out loud**: before any write, present the discovered asset list with
   counts and tell the user in plain language -- what you'll change, in which
   assets, in what order, what could break.
3. **The confirmation question must be self-contained.** Your reasoning is
   invisible to the user; a bare "edit all at once?" forces a blind choice.
   Every confirmation must restate, inside the question itself:
   > "My approach: <intent in one line>. I will: <what changes, in order>.
   > This involves these assets: <list>. How should I proceed --
   > all at once / a subset / stop?"
   Never say "this" for something you only explained in an earlier message
   or in your own head. (Origin: 2026-07-13, the user had to pick blind.)
4. **Wait for explicit confirmation.** Use a structured question if your
   platform has one. No confirmation, no writes.
5. **Do NOT fold the operation into one undo step.** Every write stays its
   own transaction in the editor's undo history, so the user can Ctrl+Z part
   of an agent's work (keep most of a generated scene, undo the last pieces).
   Never call `begin_undo_batch` / `end_undo_batch` yourself; failed scripts
   are not rolled back automatically (see Undoability). (Decision, 2026-09-08 -- an all-or-
   nothing undo of a whole generated scene is worse than pressing Ctrl+Z a
   few more times.)
6. **Checkpoint per asset**: compile + read back after each asset, report
   progress, stop at the first failure instead of plowing on.
7. If mid-task you discover the blast radius is bigger than planned:
   stop, report, re-confirm.

## The destructive boundary: beyond undo is the user's own action (decision 2026-09-08; levels and new-asset saves reopened 2026-09-10, D2)

The agent works inside the editor's undoable domain. Everything Ctrl+Z cannot
restore is done by the user, by hand, never by the agent:

- saving the level or any existing asset;
- deleting, renaming or moving assets (including ones the agent created);
- console commands and anything touching the undo history.

The executor (`bridge/executor.py`, tiers in `bridge/tiers.json`) rejects such
scripts outright; there is no confirmation flag and no dialog. Why: a
model-supplied "the user approved" flag was set without approval in 60 of 111
calls in the 2026-09-08 eval, and level switches and saves driven from the
bridge crashed the editor twice the same day. A boundary the model cannot
cross is worth more than a gate it can talk itself through.

Levels are no longer on that list (2026-09-10, D2). Opening an existing
level (`load_level`, `load_map`) and creating a new one (`new_level`,
`new_blank_map`, `new_map_from_template`) are mutate and allowed, with one
convention that is not optional: ANNOUNCE THE SWITCH FIRST. Before the
script, tell the user which level you open or create and why (see
"Level-edit consent" below). If the current level has unsaved changes, the
editor asks the user in its own dialog (the job protocol reports the job as
blocked behind a modal window until the user answers), so nothing is lost
silently. The crash that used to follow a bridge-driven level switch came
from script-level names surviving between scripts; the executor now runs
every script in its own namespace (see "Persistent Python state" below).

Saving: two cases.

- An asset YOU created in this run: `import agent_bridge_assets as aba;
  aba.save_new(asset)`. It resolves the asset's package file under the
  project's Content folder and saves only when that file does not exist yet,
  or when `save_new` itself wrote it earlier in this editor session (your own
  new asset can be saved again after more edits); otherwise it raises
  `SaveRefused` and nothing is written. The module's own helpers
  (`create_material`, `finalize`, `create_level_sequence`, ...) save through
  it. `save_new` is the only save the agent makes.
- Anything that already exists on disk (the level, an existing material,
  textures or meshes you edited): the user saves it. `save_asset`,
  `save_loaded_asset`, `save_current_level`, `save_map` and the other save
  calls are refused by the executor whatever the target.

Protocol when a task needs a step that is the user's:

1. Do the undoable part (spawn, edit, create the Blueprint, compile).
2. Stop. Tell the user exactly what to do in the editor, as one executable
   sentence with the concrete target: "press Ctrl+S to save Main", "delete
   /Game/Generated/BP_Temp in the Content Browser". Say it with `ask_user`:
   a step the executor handed to the user counts as settled only once you
   have asked, so a refused save nobody heard about shows up in the first
   `finish` as an open row (D4, 2026-09-10). The run card shows the step as
   waiting.
3. Wait for the user to say it is done, then continue.

Still allowed and undoable: spawning, editing and destroying level actors;
creating new assets and editing their content (variables, nodes, wiring,
compile); placing the agent's own Blueprints in the level.

Batch edits of pre-existing content (many actors or assets at once) stay
undoable but still deserve a dry-run first: print the list of objects about to
be affected (count + first few names) and let the user confirm the scope
before writing; more than 20 objects always.

## Undoability

- Every AgentBridgeBPLibrary write is individually transacted, and engine
  Spawns and destroys through the editor subsystems are transacted by the
  engine and appear one by one in the editor's undo history, next to the
  user's own edits, at the same granularity. Property writes on actors that
  already existed (`set_editor_property`, `set_actor_location` and the other
  setters) are NOT undo entries (measured 2026-09-09: the undo depth stayed
  unchanged), so tell the user which values you changed on existing actors;
  Ctrl+Z will not bring them back. Do not fold transactions: no `begin_undo_batch` /
  `end_undo_batch`, no `ScopedEditorTransaction` around whole recipes.
- Creating or importing an asset is NOT an undo entry (measured in
  the Content Browser, 2026-09-09; a `create_asset` call outside a transaction
  leaves the undo depth unchanged). A new or imported asset exists only in
  memory until it is saved: save the ones you created with
  `agent_bridge_assets.save_new(asset)` (new files only; see the destructive
  boundary), and for everything else end the job by telling the user to save
  (Save All), naming the asset paths. Undo all does not remove such
  assets; the one exception is a creation wrapped in `ScopedEditorTransaction`,
  whose undo invalidates the asset (it leaves the Content Browser), which is
  another reason not to wrap recipes in transactions.
- There is NO automatic rollback (decision, 2026-09-08). When a
  mutate script fails, whatever ran before the error stays in the level as
  ordinary undo entries, and the result's `note` names the actors that were
  already created. Nobody is asked in the middle of a job (decision,
  2026-09-09): never re-run the failed script as a whole, continue on those
  actors with a new `op_id` and finish the remaining steps; stop and report
  only when the remaining steps cannot proceed without the failed one. The
  user reviews once, at the end of the run: the "Run finished" banner in the
  Monitor offers Keep / Undo all, and the editor undoes the whole run on
  the click. Say in your final message what failed and what is in the level.
- Retries: reuse the same `op_id` only when the note says the script failed
  before creating anything. The executor never runs an `op_id` twice once it
  has succeeded or has created actors, so a blind retry cannot duplicate
  what is already there (origin: 2026-09-08, three point lights from three
  retries of one spawn).

## Level-edit consent & staged jobs

**Never edit or silently switch away from a level the user doesn't have
open.** (Origin: 2026-07-13 -- the agent loaded and edited TestImpactMap while
the user was looking at Main; the user only found out by accident.)

1. Before touching any level, check what's open:
   `unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()`
   (compare package name against the target).
2. If the target level is NOT the open one, say so before switching, in the
   message that precedes the script (the run card and the chat make the
   switch visible; a silent switch is what the 2026-07-13 incident was):
   "I am opening /Game/Maps/Test to place the lights there; Main stays as it
   is." When the task's scope is unclear, ask instead, self-contained:
   - **Open <level> now** -- the agent opens it with `load_level` and
     continues;
   - **Stage it** -- record as a staged job, keep working on the current task,
     and open the level when the current task finishes;
   - **Skip**.
3. `load_level` / `load_map` (opening an existing level) and `new_level` /
   `new_blank_map` / `new_map_from_template` (creating one) are allowed
   (decisions of 2026-09-10): opening touches nothing on disk and
   creating is additive. When the current level has unsaved changes the
   editor asks the user in a dialog first (the job protocol reports that
   dialog as modal until the user answers), so schedule a level switch like
   any dialog-popping step: last, announced, never sandwiched. Say which
   level you opened or created and that the previous one was left unsaved if
   it was. Never save a level yourself: that stays the user's action.

## Monitor (agent observability -- use it, always)

The plugin ships an in-editor window: **Window > Agent Bridge Monitor**
(ACTIVITY pane auto-logs every bridge request; the run cards show the plan
and the state of every step). Obligations:

- The run card comes from `set_plan` and the `step` tag on every script
  (see `skills/conventions/monitor.md`); keep the plan current with
  `set_plan` as decisions change. Staged jobs go into the plan as steps.
- Post milestones with `monitor_log("...")` (compiles, confirmations,
  failures). The user should be able to follow the whole session from this
  window without reading the chat.

## Modal-dialog operations (redirector fixup, map renames, ...)

Some editor operations pop a MODAL dialog on the user's screen and block the
whole bridge until a human clicks it. If the user isn't looking, the call
times out and the session stalls. Known poppers: `fixup_redirectors`
(Redirector Update Report), renaming/moving map assets with unresolved
soft references ("Continue with rename?"). (Origin: 2026-07-13, a live
session -- fixup was buried mid-task, the user had looked away, timeout.)

Rules:
1. **Schedule dialog-popping steps LAST** in a job, never sandwiched between
   other steps.
2. **Secure the user's attention BEFORE the call**: tell them explicitly
   "I'm about to run X, a dialog will pop on your side -- please watch for
   it and click it", and get an acknowledgment (structured question if
   available). No ack, no call.
3. If a dialog-popper is unavoidable mid-flow, split it into its own exec
   call so a timeout doesn't take other steps down with it.

## Persistent Python state vs World objects (editor-crash class)

The editor's Python interpreter keeps top-level variables alive ACROSS exec
calls. A lingering reference to a `World` object (e.g. the return value of
`duplicate_asset` on a map, or a loaded map asset) makes the editor's world
cleanup fail on the next `load_level`, which is a FATAL check ("World Memory
Leaks") -- the editor hard-crashes. (Origin: 2026-07-13, a live session;
again 2026-09-08 and 2026-09-10 while the rule below was behavioural.)

Since 2026-09-10 (D1) the executor makes the isolation structural: every
script you send is run by the editor in its own namespace, which is cleared
and garbage-collected when the script ends. Names you bind at script level
do not exist for the next script (do not rely on them; re-find actors by
label or name, re-load assets by path). Module imports persist, so
`import agent_bridge_assets as aba` works as before. What remains yours:

1. Do not stash World or level-asset objects anywhere that outlives the
   script (module attributes, a helper module's globals, a class attribute).
2. Prefer asset-path in / asset-path out: work with string paths, not held
   object references, whenever the API allows.
3. Before a level switch inside the SAME script as the work that produced
   World references, `del` them and call
   `unreal.SystemLibrary.collect_garbage()`; better, put the switch in its
   own script.

## Boundaries

- Work only inside the user's designated work root for the session. In a
  plain project that is `/Game/...`; in plugin-content pipelines (DLC-style
  shops mount content per plugin) it is whatever plugin folder the user
  assigns (e.g. `/SomePlugin/Events/<Event>/`). `/Engine/` is always
  read-only. (Updated 2026-07-13: the old "never leave /Game/" wording broke
  plugin-content workflows.)
- Never delete an asset this session didn't create, unless the user names it.
- Keep generated output inside the designated work root, grouped so the user
  can see at a glance what the agent produced -- and wipe it in one move if
  needed.
