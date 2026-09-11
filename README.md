# Unreal Agent Bridge

Let an AI agent do real work inside the Unreal Engine editor from natural
language: author Blueprint logic and materials, place and edit actors, build
sequences, and leave the user one place to review and undo it all.

The editor runs the plugin; the agent runs outside it (Claude Code through
the MCP server, or the bundled minimal agent loop) and sends Python over a
local socket. Between the two sits a safety layer that classifies every
script, makes retries idempotent, keeps everything inside the editor's undo
system, and derives a run card in the editor from what actually ran.

## Architecture

Three layers on the agent side, one plugin on the editor side.

- **Capability catalog**: generated per project from the engine's
  reflection system by the plugin's bundled scanner into
  `<Project>/Saved/AgentBridge/catalog/`: every class, method, property and
  enum with typed signatures. The agent-side tools ask the editor where it
  is and regenerate it when missing (`bridge/catalog.py`); it is searchable
  by intent (`bridge/retrieval.py`, BM25 with optional embeddings). The agent
  looks up before it writes; it never guesses an API from memory.
- **Skills** (`skills/`): the agent's operating manual. `SKILL.md` is the
  entry point; `conventions/` hold the rules that are always in force (safety
  boundary, undoability, Blueprint idioms, Unreal Python pitfalls, the run
  card); `recipes/` hold verified step-by-step procedures for one intent each.
- **Improvisation and harvest**: when no recipe fits, the agent composes from
  the catalog in small verified steps, then writes a recipe draft for the
  missing intent into `recipes/_incubator/` for human review.
- **The plugin** (`plugin/AgentBridge`, C++, UE 5.7): a loopback TCP job
  protocol (submit, status, result; modal and progress windows reported),
  Python executed in the editor's own interpreter with each script isolated
  in its own namespace, a Blueprint-authoring function library (create
  Blueprints, variables, components, nodes, wiring, pin defaults, compile,
  graph dumps, inherited-component overrides), undo doors, and the Agent
  Bridge Monitor window: one card per run, a chat pane with a built-in agent,
  a session indicator.

## Components

```
plugin/AgentBridge/   UE editor plugin (C++) + bundled Python: catalog scanner, asset helpers (materials, sequencer, save_new)
bridge/               transport (job protocol client), executor (safety layer), tiers.json, MCP server, catalog locator, retrieval
agent_loop/           minimal hand-written agent loop: propose, validate, execute; the Monitor chat runs it
skills/               SKILL.md entry, conventions, recipes, incubator
eval/                 referee, task sets, harness eval (see eval/README.md)
```

## Install

Once per machine, then once per project, then point an agent at it.

1. **Agent side, once**: Python 3.10 or newer on the machine, then from the
   repository root `.\setup.ps1`. It creates `agent_loop\.venv`, installs the
   packages (the MCP server, retrieval, the bundled loop) and downloads the
   embedding model into the plugin folder (`-NoModel` skips it; intent search
   then runs on BM25 alone). The bundled loop and the Monitor's built-in
   agent call models through OpenRouter: put your own key in
   `agent_loop\.env` (`setup.ps1` creates it from `.env.example`;
   `OPENROUTER_API_KEY=...`). The MCP path needs no key: the connected
   client brings its own model.
2. **Project side, once per project**: Unreal Engine 5.7, Windows, a
   C++-enabled project (or a prebuilt plugin). Copy or junction
   `plugin/AgentBridge` into the project's `Plugins/` folder, enable "Agent
   Bridge" (the Python Editor Script Plugin comes with it), turn on Python
   Developer Mode (Project Settings > Plugins > Python, so the scanner sees
   typed signatures), restart. The Output Log shows
   `AgentBridge listening on 127.0.0.1:55557`.
3. **Prepare the catalog**: Window > Agent Bridge Monitor > "Prepare
   catalog". The editor scans its reflected API into the project's
   `Saved/AgentBridge/catalog/` (a few seconds) and then builds the retrieval
   index with the agent-side Python (a minute, a few with embeddings;
   progress in the Details pane). The row above the cards shows a green dot
   and "Catalog: ready" when done; the scan date and what was built are in
   the Details pane.
   Rescan after an engine upgrade, after enabling, updating or removing any
   plugin (this one included), or after adding or changing C++ classes in
   the project; Blueprint, asset and level changes need no rescan. An agent
   that finds no catalog scans it itself, so a wiped Saved folder is not
   fatal, only slow at the wrong moment.
4. Register the MCP server with your client, for example Claude Code or the
   Claude desktop app:

```json
{ "mcpServers": { "unreal-bridge": { "command": "python", "args": ["<repo>/bridge/mcp_server.py"] } } }
```

`python bridge/client.py ping` answers `pong` when the editor is up.

## Use

- **Through MCP**: the agent calls `unreal_skill_docs` once, then
  `unreal_begin_run`, `unreal_set_plan`, `unreal_exec` with a `step` tag on
  every script, `unreal_screenshot` to see the viewport, `unreal_end_run`.
  `unreal_find_function` searches the catalog by intent.
- **Through the bundled loop**: `python agent_loop/run.py` opens a session;
  type instructions, answer the agent's questions, `exit` to leave.
- **Inside the editor**: Window > Agent Bridge Monitor. In built-in mode the
  chat pane runs the bundled loop as a child process; in external mode it
  shows the cards of whatever agent is connected.

Every run becomes one card: a title, one row per step whose status is derived
from the scripts that ran (not started, in progress, finished, failed,
waiting for you, interrupted), a collapsed Details block with what was
created and how many Ctrl+Z presses return the level to before the run, and
Keep / Undo all buttons. The plugin performs Undo all itself, so the click
works after the agent has gone.

## The safety layer

`bridge/executor.py`, shared by every agent that uses the shipped runtimes:

- **Tiers as data** (`bridge/tiers.json`): a script is query, mutate or
  destructive by the calls it contains. Destructive means beyond undo (saving
  existing assets or the level, deleting, renaming or moving assets, console
  commands, the undo history) and is refused: the agent hands that step to
  the user in one executable sentence. An asset the agent created is saved
  with `save_new`, which refuses to overwrite anything already on disk.
- **Idempotent retries**: an `op_id` that succeeded, or that created actors
  or assets before failing, is never executed again; the result names what
  already exists so the agent continues instead of duplicating.
- **No automatic rollback**: every write stays its own undo entry; a failed
  script leaves its partial changes and the note says exactly what they are.
- **Script isolation**: each script runs in a fresh namespace in the editor,
  so a held World reference can never crash the next level switch.
- **Audit**: one JSON line per call.

What it is not: a security boundary. The layer lives in the Python client;
a process that talks to the port directly gets no tiers, and the editor's
CPython can reach the operating system. It protects a well-meaning agent
from mistakes inside the editor; protection against intent needs process
level measures (a restricted account, no network egress, a static scan).

## Evaluation

`eval/` holds a referee that checks editor state and resets the level to a
marker after every task, a task set for API use, Blueprint authoring and
handovers, and a harness eval that replays weak points through the bundled
loop with a scripted user on two models. The method and the reasons behind
the current design of the run card are in `eval/README.md`.

## Limits

- Windows only; UE 5.7; the plugin must be built for the engine in use.
- The catalog covers native classes; the user's own Blueprints are discovered
  through the asset registry at run time.
- A step counts as finished when its script exits cleanly; the referee, not
  the executor, checks results against the level.
- Helper coverage (`agent_bridge_assets`) is partial by design: the agent is
  free to use any engine API the catalog describes.
- Niagara graphs, Animation Blueprints, UMG and landscape tools have no doors.

This is a from-scratch learning rebuild of an idea explored by
[TornLux/UnrealBridge](https://github.com/TornLux/UnrealBridge) (MIT).
