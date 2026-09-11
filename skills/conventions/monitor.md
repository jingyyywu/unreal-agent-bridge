# Conventions: Monitor Window

The Agent Bridge Monitor (Window > Agent Bridge Monitor) is the USER'S window,
not the agent's scratchpad. Everything in it must make sense to someone who
knows their project but knows nothing about this tool's internals.

## What the window shows (since 2026-09-09)

- A catalog row: a green dot and "Catalog: ready" when this project's
  capability catalog is scanned and indexed, a grey dot and "Catalog: not
  prepared" otherwise, a spinner while the Prepare / Rescan button's work
  runs (the scan date and what was built go to the activity log). The user
  runs it once per project and after engine, plugin or C++ changes; an agent
  never needs to ask for it.
- A status line: what the editor is doing right now ("running j-0084 since
  00:31:02: ...", "idle. last job j-0084 done in 0.1 s"). It reflects scripts
  in the editor, not the model thinking.
- A Clear button. It empties the run history and the activity log. It is
  greyed out while a job is live (running, or waiting for the user's
  answer): history is cleared between jobs, never under a live one. Every
  job completes, so the lock never lasts: the model closes it, leaving the
  session (exit, Ctrl+C, interpreter exit) closes it, and if the agent
  process dies the editor closes it at once. The agent's presence is one TCP
  connection kept open for the life of the session ("attach"); the operating
  system closes it when the process ends, and the editor finishes that
  session's running or waiting cards ("The agent disconnected before
  finishing this job"); the step that was in progress reads "interrupted"
  with a red no-entry icon, never a spinner on a finished card. No heartbeat,
  no timer: a slow script changes nothing.
- Run cards, newest on top, 30 kept. One card = one run = one user
  instruction. A card has a bold title, "running since HH:MM:SS" or "Run
  finished in 14 s", one numbered row per step with a status icon and word
  (not started / in progress (attempt N) / finished / failed / skipped), a
  summary (what was created, how many Ctrl+Z return the level to before the
  run) under a "Details" toggle that is collapsed by default on a finished
  card (a big job's summary runs to many lines; the rows already say how the
  job went; a live card shows its line, the question it waits on, without a
  click), and, when there is something to undo, Keep / Undo all buttons
  inside the card. "Undo all" is executed by the editor itself, so the
  click works after the agent has exited. After the click the card reads
  "Kept" or "Undone: ...". Undo all belongs to the NEWEST finished job only,
  while the undo history is untouched: as soon as the history moves (the
  user's own edit or selection, or the next job's first change) or the next
  job sends its first script, the open question is answered Keep by itself
  ("Kept: kept automatically ..."). Jobs are undone one at a time, never the
  first of a hundred.
- A collapsed activity log (every bridge request, timestamped).

## Chat pane and built-in agent (since 0.4, 2026-09-09)

The Monitor is the user's whole workplace: they talk to the agent in it and
never need a terminal. Below the run cards, split from them by a draggable
divider, sits the chat pane; above the status line sits the session dot.

- Session dot: green with "Agent session: active (s-...)" while at least
  one agent presence connection ("attach") is open, grey with "Agent
  session: none" otherwise. It follows presence, not a process: the built-in
  agent attaches on its first job, so the dot lights after the first message
  and goes off when its process exits; an external agent lights it the same
  way.
- Agent mode, two choices in the pane's header: "Built-in agent" (the editor
  runs the agent loop itself as a child process, `agent_loop/monitor_run.py`
  with the venv Python, talking over stdin/stdout, one JSON line per
  message) and "External agent" (the user runs an agent of their own that
  connects to the bridge; the input, Send, New chat and the model picker are
  disabled, the transcript stays visible). Switching to External while a
  built-in session is live ends that session. The mode persists in the
  editor settings.
- Model picker: the ids listed in Project Settings > Plugins > Agent Bridge
  (default "anthropic/claude-sonnet-5" and "openai/gpt-4.1-mini"). It applies
  to the NEXT session and is disabled while one is live ("Start a new chat
  to change the model"). The last choice persists.
- Transcript: the user's messages right-aligned in blue, the agent's replies
  in neutral boxes whose text can be selected and copied, error lines in
  red, system lines in grey ("Session ended", "The agent process exited
  unexpectedly (code N)"), and a spinner with "working" while a reply is
  pending. The last 200 messages are kept. The agent's step log (what the
  loop prints while it works) goes to the Details activity log as
  "agent: ...", never into the transcript.
- Input: multi-line box, Enter sends, Shift+Enter inserts a newline, plus a
  Send button. Empty messages are ignored.
- Session semantics: the FIRST message of a chat starts the session (the
  process is spawned, then the message is piped to it). "New chat" ends the
  current session (the process is asked to exit by closing its input; after
  5 s without exit it is terminated) and clears the transcript, but does NOT
  start a new one: the next message does. If the process cannot start, the
  transcript shows a red line naming the resolved Python path and the
  settings section. Closing the editor kills a live process.
- Settings (Project Settings > Plugins > Agent Bridge, per user): Python
  executable, agent script, working directory (empty = defaults relative to
  the project: `<ProjectDir>/../agent_loop/.venv/Scripts/python.exe`,
  `<ProjectDir>/../agent_loop/monitor_run.py`, `<ProjectDir>/../agent_loop`),
  model list, default model, agent mode. The port needs nothing: the plugin
  is always the server, both kinds of agent are its clients.

The content rules below are unchanged: run cards and the activity log show
the agent's work on the user's project, whichever way the agent is run.

The rows are NOT written by the model into the window; they are derived by
the executor from what actually ran (truth comes from execution, the same
principle as the safety layer). The model supplies only the words.

## What the model supplies: set_plan and step

- Before the first `unreal_exec`, call `set_plan(title, steps)` (MCP:
  `unreal_set_plan`). The hand-written loop asks for it before the first
  script; the MCP path runs without a plan and then shows a card with no
  rows.
- **Title: 3 to 6 words in the user's terms**, e.g. "Spawn three point
  lights", "Two interactive Blueprints", "Add forest to scene". Not the whole
  instruction (that is the tooltip), not an op_id.
- **Steps: one short sentence per outcome the user cares about, 1 to 7.**
  "Create BP_Door", "Wire BeginPlay to a print", "Place both in the level".
  Lookups, recipe reads, compiles and retries are NOT steps. (Origin:
  2026-07-13 -- five internal sub-steps of "Update BP_Door" leaked into the
  user's list.)
- **Tag every `unreal_exec` with `step` (1-based), or `steps` (a list) when
  one script covers several.** Only listed steps are marked. The row turns
  "in progress" when its script runs, "finished" when a later step starts
  after a successful script, "failed" when the run moves on after a failed
  one; a retry after a failure shows "(attempt 2)". A script without a tag,
  or with a step number outside the plan, still runs; its result's `note`
  says that no row was updated.
- Do the steps in order, one script per step. A step whose script the
  executor refused as the user's own action (a save, a delete) reads
  "waiting for you" with the yellow icon: it is the handover.
- Call `set_plan` again to revise. Rows are identified by their label: a
  row that ran keeps its result under the same label, a new label is a new
  row, a row that ran can never be removed (a re-plan that leaves it out
  keeps it at the end), and a step you will not do is simply left out, or
  left not started and explained in the finish note (it then reads
  "skipped"). Rows never reached when the loop stopped the model (its step
  budget, or a repeated call) stay "not started".
- **Never post internal or meta work**: plugin development, rebuilds, skill
  file updates, catalog scans, incubator harvesting. Those happen silently.
  The bright line is the bridge: if a script changes the user's project, it
  belongs to a step; if it only touches the tool's own code or docs, it
  never appears.

## Activity pane rules

- Auto-logging of bridge calls is built in; add `monitor_log` lines only for
  milestones the user cares about ("6 assets moved, all references intact"),
  not chatter.

## Session flow

- One job is one run. The hand-written loop opens it (`begin_run`) with the
  user's instruction and closes it (`end_run`) when the model's reply does
  not ask anything; the MCP server exposes `unreal_begin_run` /
  `unreal_end_run` and the model calls them at the start and the end of a
  task. The card exists only once the job talks to the editor: it appears
  with the first script (the plan already in it), never for a plan alone, a
  question alone or a chat-only turn, and it is finished when the run closes.
- The harness never guesses from the text. Every script result carries
  `plan` (the status of every row, as the user sees it). The model decides
  how the job ends: `finish(note)` ends it; the first finish while rows are
  failed, not started, or handed to the user without telling them comes
  back with that list once, so the model can retry, ask, or finish again
  with a note that says what was left and why (the second finish is
  accepted as it is and the card shows the rows as they are);
  `ask_user(question)` keeps the job open for the user's answer (MCP:
  `unreal_wait_user`); a plain text reply is sent back. Whenever the plan
  changes (the user drops a step, a step turns out impossible), the model
  calls `set_plan` again. If the job has already sent scripts its card turns
  amber, "waiting for your answer since HH:MM" (a question before any script
  shows nothing), and the user's next message continues the same run, same
  plan, same undo marker. Ask only when the answer is needed to go on; do
  the possible parts first.
- Until 2026-09-10 the plan was a contract: each step carried `todo` or
  `skip`, untagged or out-of-plan scripts were refused before they ran, and
  finish was refused as often as the contract was unmet. Measured on two
  models it cost turns everywhere and protected nothing the level check and
  the op_id dedupe did not: a weak model read "skip" as "done" and looped
  for twelve turns after the level was already right. The rows stayed; the
  refusals went (`eval/README.md`, "Why the plan stopped being a contract").
- The end-of-run card is the user's ONE review point: nothing asks them
  mid-run, and they do not have to watch the chat while the agent works.
  A failed script leaves its partial changes; the agent continues with the
  remaining steps and stops only when they cannot proceed without the
  failed one (safety.md).
- The run cards come from `set_plan` and the step tags alone; the old flat
  task door (`monitor_set_tasks`) is no longer part of the agent's text and
  is not to be called.
