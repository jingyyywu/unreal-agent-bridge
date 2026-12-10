<p align="center">
  <img src="media/hero.png" width="880" alt="Unreal Agent Bridge. On the left an agent is asked to make the hallway lamp blink. On the right the Unreal editor shows a finished run card with Keep and Undo all buttons. Between them a small pixel Blueprint node with a blue cap holds the two wires together.">
</p>

# Unreal Agent Bridge

**Tell an agent what you want. It does the work inside the Unreal editor.
You get one card to review and one button to undo it.**

Blueprint logic, materials, actors, sequences: the agent authors them from
natural language by running Python in your editor. It looks up the real API
of your project before it writes a line, it shows you what actually ran, and
it hands back anything it could not take back for you (a save, a delete).

<p align="center">
  <img src="media/capabilities.png" width="880" alt="Six stickers with captions: Blueprints (variables, nodes, wiring, compile), Materials (parameters, graphs, outputs), Level actors (spawn, edit, query), Sequencer (bindings, tracks, keys), Assets (textures, meshes, data tables), Media (players, sources, screen materials).">
</p>

> The little node with the blue cap is Pin: a Blueprint node that woke up.
> Pin carries scripts across the bridge and has no opinions about your level.

## What happens when you ask

1. **You ask.** "Make the hallway lamp blink", from Claude Code, any MCP
   client, or the chat pane inside the editor.
2. **It looks things up.** Every class, method, property and enum of your
   project sits in a catalog generated from the engine's own reflection
   data, searchable by intent. The agent never guesses an API from memory.
3. **It does the work.** Python runs in the editor's own interpreter. A C++
   library adds the doors Unreal's Python does not have, such as authoring
   Blueprint graphs.
4. **You review.** One card per run: what was planned, what really happened,
   Keep or Undo all.

## One run, one card

<p align="center">
  <img src="media/run-card.png" width="880" alt="The Agent Bridge Monitor window. A run card titled Dress the town square lists four steps: three finished, and Save the level marked waiting for you. Below the card are Keep and Undo all buttons and a chat pane. Three notes point at the card: rows come from execution, saving is yours, one click home.">
</p>

Every run becomes one card in **Window > Agent Bridge Monitor**.

- **A title and one row per step.** The model supplies the words; the status
  of each row is derived from the scripts that ran.

  | Status | Meaning |
  |---|---|
  | not started | no script for this step yet |
  | in progress | its script is running; a retry shows "attempt 2" |
  | finished | its script exited cleanly |
  | failed | its script failed and the run moved on |
  | waiting for you | the step is beyond undo, so it is yours (a save, a delete) |
  | interrupted | the agent disconnected in the middle of it |

- **Details**, collapsed: what was created, and how many Ctrl+Z presses take
  the level back to before the run.
- **Keep / Undo all.** The plugin performs Undo all itself, so the click
  works after the agent has gone. It belongs to the newest run while the
  undo history is untouched; once you edit something or the next run starts,
  the card settles on Kept.

The same window has a chat pane with a built-in agent, so you never have to
leave the editor. Running your own agent instead? Switch the pane to external
mode and it shows that agent's cards.

The picture above is a drawing. This is the real thing, in Unreal Engine 5.7:
the Monitor docked beside a level, after the built-in agent was asked to
"hang a ceiling lamp over the table and make its light blink slowly".

<p align="center">
  <img src="media/ui-editor.png" width="880" alt="Screenshot of the Unreal editor. The viewport shows two chairs, a table and a ceiling lamp hanging above it. On the right the Agent Bridge Monitor shows a finished run card with four steps, Keep and Undo all buttons, and the built-in agent's chat. The editor's Undo History lists the agent's edits one by one.">
</p>

<p align="center">
  <img src="media/ui-monitor.png" width="440" alt="Screenshot of the Agent Bridge Monitor panel on its own: agent session and catalog status, the run card Ceiling Lamp Over Table with four finished steps and Keep and Undo all buttons, and below it the built-in agent's chat pane with its reply and a message box.">
</p>

## Quick start

You need Windows, Unreal Engine 5.7, Python 3.10 or newer, and a C++-enabled
project (or a prebuilt plugin).

**1. Agent side, once per machine.** From the repository root:

```powershell
.\setup.ps1
```

It creates `agent_loop\.venv`, installs the packages (the MCP server,
retrieval, the bundled loop) and downloads the embedding model into the
plugin folder. `-NoModel` skips the download; intent search then runs on BM25
alone.

**2. Project side, once per project.**

- Copy or junction `plugin/AgentBridge` into the project's `Plugins/` folder.
- Enable "Agent Bridge". The Python Editor Script Plugin comes with it.
- Turn on Python Developer Mode (Project Settings > Plugins > Python), so
  the scanner sees typed signatures.
- Restart. The Output Log shows `AgentBridge listening on 127.0.0.1:55557`.

**3. Prepare the catalog.** Window > Agent Bridge Monitor > "Prepare
catalog". The editor scans its reflected API into the project's
`Saved/AgentBridge/catalog/` (a few seconds), then builds the retrieval index
with the agent-side Python (a minute, a few with embeddings; progress in the
Details pane). A green dot and "Catalog: ready" mean it is done; the scan
date and what was built are in the Details pane.

<details>
<summary>When to rescan</summary>

Rescan after an engine upgrade, after enabling, updating or removing any
plugin (this one included), or after adding or changing C++ classes in the
project. Blueprint, asset and level changes need no rescan. An agent that
finds no catalog scans it itself, so a wiped Saved folder is not fatal, only
slow at the wrong moment.

</details>

**4. Point an agent at it.** Register the MCP server with your client, for
example Claude Code or the Claude desktop app:

```json
{ "mcpServers": { "unreal-bridge": { "command": "python", "args": ["<repo>/bridge/mcp_server.py"] } } }
```

`python bridge/client.py ping` answers `pong` when the editor is up.

**Which key do I need?** None for the MCP path: the connected client brings
its own model. The bundled loop and the Monitor's built-in agent call models
through OpenRouter: put your own key in `agent_loop\.env` (`setup.ps1`
creates the file from `.env.example`; `OPENROUTER_API_KEY=...`).

## Three ways to drive it

| Way | How | What you get |
|---|---|---|
| Your own agent, through MCP | register `bridge/mcp_server.py` | the tools below, in Claude Code or any MCP client |
| The bundled loop | `python agent_loop/run.py` | a terminal session: type instructions, answer the agent's questions, `exit` to leave |
| Inside the editor | Window > Agent Bridge Monitor | built-in mode runs the bundled loop as a child process behind the chat pane; external mode shows the cards of whatever agent is connected |

The MCP tools:

| Tool | What it does |
|---|---|
| `unreal_skill_docs` | hands the agent its operating manual; called once |
| `unreal_begin_run`, `unreal_end_run` | open and close a run, which is one card |
| `unreal_set_plan` | the card's title and steps |
| `unreal_exec` | run a script, tagged with the `step` it belongs to |
| `unreal_find_function` | search the catalog by intent |
| `unreal_screenshot` | look at the viewport |
| `unreal_wait_user` | keep the run open while a question waits for you |
| `unreal_ping` | answers `pong` |

## How it works

<p align="center">
  <img src="media/architecture.png" width="880" alt="The architecture drawn as a Blueprint graph. Catalog and Skills feed data pins into Your agent. Your agent sends scripts to the Safety layer (tiers, op_id, audit), which crosses a loopback TCP connection on 127.0.0.1:55557 into the Editor plugin (job queue on the game thread, Python with a fresh namespace per script, Blueprint doors, Monitor).">
</p>

The editor runs the plugin. The agent runs outside it and sends Python over
a local socket. Between the two sits a safety layer.

| Piece | Where | What it is |
|---|---|---|
| Capability catalog | `<Project>/Saved/AgentBridge/catalog/` | Every class, method, property and enum with typed signatures, generated per project from the engine's reflection system by the plugin's bundled scanner. The agent-side tools ask the editor where it is and regenerate it when missing (`bridge/catalog.py`). Searchable by intent (`bridge/retrieval.py`, BM25 with optional embeddings). |
| Skills | `skills/` | The agent's operating manual. `SKILL.md` is the entry point; `conventions/` hold the rules that are always in force (safety boundary, undoability, Blueprint idioms, Unreal Python pitfalls, the run card); `recipes/` hold verified step-by-step procedures, one intent each. |
| Improvisation and harvest | `skills/recipes/_incubator/` | When no recipe fits, the agent composes from the catalog in small verified steps, then writes a recipe draft for the missing intent. A human reviews it before it joins the library. |
| Safety layer | `bridge/executor.py`, `bridge/tiers.json` | Classifies every script, makes retries idempotent, writes the audit log, and derives the run card from what actually ran. Shared by every agent that uses the shipped runtimes. |
| The plugin | `plugin/AgentBridge` (C++, UE 5.7) | A loopback TCP job protocol (submit, status, result; modal and progress windows reported). Python executed in the editor's own interpreter, each script in its own namespace. A Blueprint-authoring function library (create Blueprints, variables, components, nodes, wiring, pin defaults, compile, graph dumps, inherited-component overrides). Undo doors. The Monitor window: one card per run, a chat pane with a built-in agent, a session indicator. |

How good is "searchable by intent"? On the 30-query set in
[`bridge/RETRIEVAL_EVAL.md`](bridge/RETRIEVAL_EVAL.md), the hybrid of BM25
and embeddings puts a right function in the top five for 93% of the queries
(BM25 alone: 67%). The same file says which part of that gain was the system
and which part was a corrected answer key.

## The safety layer

<p align="center">
  <img src="media/safety.png" width="880" alt="Three tier cards. Query: just looking, runs. Mutate: changes the open editor, never a saved file; runs, undo stays in your hands. Destructive: beyond undo, that one is yours; refused, handed to you. Below: retries never duplicate, no silent rollback, everything is logged. Footnote: a guard rail against mistakes, not a security boundary.">
</p>

- **Tiers as data** (`bridge/tiers.json`). A script is query, mutate or
  destructive by the calls it contains. Destructive means beyond undo: saving
  existing assets or the level, deleting, renaming or moving assets, console
  commands, the undo history itself. Such a script is refused, and the agent
  hands that step to you in one sentence you can act on. An asset the agent
  created is saved with `save_new`, which refuses to overwrite anything
  already on disk.
- **Idempotent retries.** An `op_id` that succeeded, or that created actors
  or assets before failing, is never executed again. The result names what
  already exists, so the agent continues instead of duplicating.
- **No automatic rollback.** Nothing is folded into one big undo step and
  nothing is rolled back behind your back. A failed script leaves its partial
  changes, and the note says exactly what they are.
- **Script isolation.** Each script runs in a fresh namespace in the editor,
  so a held World reference can never crash the next level switch.
- **Audit.** One JSON line per call.

**What it is not: a security boundary.** The layer lives in the Python
client; a process that talks to the port directly gets no tiers, and the
editor's CPython can reach the operating system. It protects a well-meaning
agent from mistakes inside the editor. Protection against intent needs
process-level measures (a restricted account, no network egress, a static
scan).

## What is in the box

```
plugin/AgentBridge/   UE editor plugin (C++) + bundled Python: catalog scanner, asset helpers (materials, sequencer, save_new)
bridge/               transport (job protocol client), executor (safety layer), tiers.json, MCP server, catalog locator, retrieval
agent_loop/           minimal hand-written agent loop: propose, validate, execute; the Monitor chat runs it
skills/               SKILL.md entry, conventions, recipes, incubator
eval/                 referee, task sets, harness eval (see eval/README.md)
media/                the pictures on this page (pixel drawings and two real screenshots)
```

## Evaluation

`eval/` holds a referee that checks editor state and resets the level to a
marker after every task, a task set for API use, Blueprint authoring and
handovers, and a harness eval that replays weak points through the bundled
loop with a scripted user on two models. The method, and the reasons behind
the current design of the run card, are in [`eval/README.md`](eval/README.md).

## Limits, stated plainly

- Windows only; UE 5.7; the plugin must be built for the engine in use.
- The catalog covers native classes; your own Blueprints are discovered
  through the asset registry at run time.
- A step counts as finished when its script exits cleanly; the referee, not
  the executor, checks results against the level.
- Undo all covers what the editor records as undo entries: spawns, destroys,
  Blueprint edits. Property writes on actors that already existed and newly
  created assets are outside the undo history; the agent tells you which
  values it changed and which assets to save
  (`skills/conventions/safety.md`, Undoability).
- Helper coverage (`agent_bridge_assets`) is partial by design: the agent is
  free to use any engine API the catalog describes.
- Niagara graphs, Animation Blueprints, UMG and landscape tools have no doors.

## License

MIT, see [`LICENSE`](LICENSE).

<p align="center">
  <img src="media/pin.png" width="112" alt="Pin.">
</p>
