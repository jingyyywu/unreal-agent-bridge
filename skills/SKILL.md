# Unreal Agent Bridge: Skill Library Entry Point

> Audience: an AI agent. After reading this file you know how to connect to
> Unreal, how to look up the capability catalog, what workflow to follow for
> a task, and what your obligations are afterwards.

## 0. Scope statement (read this before being ambitious)

This tool is deliberately scoped to **relatively simple, well-bounded
Blueprint work**: parameterized actors, small logic graphs, batch edits,
asset hygiene. It is NOT trying to be an autonomous refactoring engine.
Agent-generated spaghetti that humans can't track is a worse outcome than
not automating at all. When a task smells like a large refactor (an interface
wired into many BPs, function-library signature changes, soft-reference webs),
your default is to **slow down and put the human in the loop** (see the
complex-edit protocol in conventions/safety.md) -- or say plainly that this
is beyond the tool's current scope and propose doing a smaller slice.

## 0.5 Operating mode -- read `skills/MODE.md` first

`skills/MODE.md` carries the switch on its `MODE:` line -- `DEVELOPMENT` or
`RELEASE`. Read it at session start and apply the matching behavior below.
Any unrecognized value is treated as `RELEASE` (the restrictive default).
The user flips the mode by editing that one line -- nothing else changes.

- **DEVELOPMENT (current)**: the user is the tool's developer. For every
  request, design the IDEAL solution first -- the way a senior UE developer
  would build it (conventions/bp_idioms.md) -- and only then check whether
  the bridge supports it. If it doesn't, **stop and report the gap**: "the
  correct way needs X; the bridge lacks it; extend the bridge?" Extending
  together is the expected outcome. Silently downgrading to a workaround is
  a failure mode. A workaround may proceed only when the user explicitly
  accepts the tradeoff -- and workarounds are **never harvested** into the
  recipe library. The library holds correct solutions only.
  (Origin: the Tick-polling proximity draft was rejected for exactly this,
  2026-07-13.)
- **RELEASE (later)**: the toolset is frozen. Agents use what the bridge and
  library provide; modifying the plugin, the skills, or the bridge is out of
  bounds. When something cannot be done correctly with available tools, say
  so plainly instead of improvising around it.

## 1. Connecting

### First contact with a NEW project (do this before running anything)

The first time you work against a project that has never used the bridge,
do NOT probe by trial and error -- failed pings and import errors waste
tokens. Ask the user to confirm, in one message, that all three are done,
and only then run:

1. **AgentBridge plugin enabled** in that project (Edit > Plugins > search
   "Agent Bridge") -- requires an editor restart.
2. **Python Editor Script Plugin enabled** (usually already on; same Plugins
   browser).
3. **Python Developer Mode ON**: Project Settings > Plugins > Python >
   Developer Mode -- also needs an editor restart to generate the PythonStub
   (`Intermediate/PythonStub/unreal.py`). Without it the catalog scan still
   works but produces **untyped** method signatures; with it you get full
   parameter types. Enable it BEFORE the first scan.

Wait for the user's "all set", then: `ping` -> catalog check (see section 2;
missing -> silent re-scan) -> work. If ping fails after the user confirms,
report it plainly instead of retrying in a loop.

### Day-to-day connecting

With the Unreal editor open (plugin AgentBridge loaded; Output Log shows
`listening on 127.0.0.1:55557`):

```
python bridge/client.py ping                 # connectivity test -> pong
python bridge/client.py exec "<python>"      # run one statement
python bridge/client.py exec-file <path.py>  # run a file (tasks <= 30 s)
```

Code you send executes inside the editor; `import unreal` is available. Our own
C++ doors live in `unreal.AgentBridgeBPLibrary` (create BP / add variable /
add nodes / wire pins / set pin defaults / compile / inspect pins).

## 2. Looking things up in the capability catalog (Layer 1)

The catalog is the CURRENT PROJECT's, scanned from the reflection system
into `<Project>/Saved/AgentBridge/catalog/` by the plugin's bundled scanner,
with typed signatures:

- `index.json` -- name -> kind / file path. Start here to locate anything.
- `all.jsonl` -- one entry per line, good for grep-style coarse search
  ("which classes relate to Light").
- `classes/<letter>/<ClassName>.json` -- methods (the `typed` field carries the
  fully typed signature) + properties (type / read-write / description).
- `enums/<letter>/<EnumName>.json` -- member names and values.

**Search by intent first, then browse by name.** `unreal_find_function("set light intensity")` (MCP) / `catalog_search` (agent_loop) returns the top methods as `Class.method | typed signature` from a retrieval index over every method in the catalog (BM25, optionally hybrid with embeddings; see `bridge/retrieval.py`, numbers in `bridge/RETRIEVAL_EVAL.md`). Use it whenever you do not already know the exact class; then look the class up by name.

Rule: **look it up before you write code; never guess an API from memory.**
Not in the catalog is not not in the engine (it may be unexposed to Python), but
everything in the catalog is guaranteed callable.

**Catalog location & lifecycle**: one catalog per project, in that project's
`Saved/AgentBridge/catalog/`, generated inside the editor by
`import agent_bridge_scan; agent_bridge_scan.run()` (about 7 s; an optional
`out_root` argument redirects it). The agent-side tools (`catalog_lookup`,
`catalog_search`, `unreal_find_function`) ask the running editor where the
project's Saved folder is (`bridge/catalog.py`). The user prepares it once
per project with the Monitor's "Prepare catalog" button (scan plus retrieval
index); the tools run the scan themselves only when the catalog is missing,
so you never need to know the path or ask for a scan; set
`AGENTBRIDGE_CATALOG` only to point them at a copy. The plugin folder itself
is never written to at runtime. Project Saved folders get wiped routinely:
the catalog is a regenerable cache, a missing one is regenerated, never
reported as a problem.

**The user's OWN Blueprints are not in the catalog** (it scans native classes)
but are fully usable -- discover and use them like this:
- Discover: AssetRegistry (`get_assets_by_path`) lists their BPs;
  `get_blueprint_overview` reads any BP's functions/variables/components.
- Use as a variable type: `add_variable(bp, "X", "object:<TheirBP>_C", ...)`.
- Call their BP function-library functions:
  `add_call_function_node(bp, "<TheirLib>_C", "<Fn>", ...)`.
- Precondition: LOAD the asset first (`EditorAssetLibrary.load_asset`) --
  unloaded BP classes don't resolve by name.

## 3. Workflow (the core)

### Step 1: Decompose (the first principle of Layer 3)

Break complex tasks into **the most generalizable atomic intents** -- down to
the granularity where each piece would apply unchanged in any other project.

Teaching case -- task: "make a new blueprint with a 3 Hz blinking light plus a
small sphere orbiting that light at some speed". Wrong: treat it as one
monolithic skill ("blinking-light-with-orbiting-sphere"). Right decomposition:

1. `a light blinking at n Hz` -> existing recipe
   `recipes/lighting/make_blinking_light.md`
2. `a mesh rotating / translating / scaling relative to some actor or component
   at speed x` -> generalized recipe
   `recipes/animation/animate_relative_to_actor.md`

Composition happens in YOUR plan (run both recipes against the same BP), not
by minting a new composite skill.

### Step 2: Match against recipes

Check `recipes/INDEX.md`. **Also check `skills/overlay/INDEX.md` if that
folder exists** -- it holds project-specific recipes (gitignored,
machine-local) and counts as part of the library at match time. If the user
has relocated the overlay, `bridge/extra_skill_dirs.local.txt` points to it;
if a path listed there is dead, ask the user to re-point it (that is the ONLY
case where you ask about overlay location). If a recipe exists, follow it (it
carries the parameter schema, steps, pitfalls, and acceptance checks).

### Step 3: No recipe -> Layer 3 improvisation

Search the catalog -> compose in small steps -> **validate every small step
immediately** (compile / read state back / screenshot: `unreal_screenshot`
through the MCP server returns the viewport as an image, the only way to see
an empty or black scene that counts and bounds would call fine), never pile
everything up and check at the end.

### Step 4: Harvest (an obligation, never skipped)

After a successful Layer 3 improvisation, write a recipe draft for **each
missing atomic intent** (not the composite task) using
`recipes/_incubator/_TEMPLATE.md` and save it into `recipes/_incubator/`.
The composite itself is only harvested if the same combination shows up a
second time. When the user corrects you ("this parameter should be instance
editable"), that becomes a conventions draft -- same incubator flow.

### Step 5: Force the review (don't let drafts rot)

Never end the session with drafts silently sitting in the incubator. For each
draft, **actively prompt the user with an explicit choice** -- use your
platform's structured-question tool if you have one (multiple-choice UI),
otherwise ask a direct question they must answer:

> Draft `<name>` (<intent in one line>). Promote?
> a) Promote to `recipes/<domain>/` (generic -- goes to the OFFICIAL repo,
>    regardless of which project it was born in)
> b) Move to the overlay/_local pack (content embeds project
>    specifics: asset paths, naming rules, pipeline conventions)
> c) Needs changes (say what)        d) Discard
>
> Routing is decided by CONTENT, not birthplace: a generic skill discovered
> in a specific project still belongs to the official library.

If the user picks (a), YOU do the promotion mechanics immediately: move the
file into the domain folder, strip the draft header, and **register it in
`recipes/INDEX.md`** -- an unregistered recipe does not exist (Step 2 only
searches the index). If (b), move it to the current project's overlay folder
`skills/overlay/<project>/recipes/` and register it in
`skills/overlay/<project>/INDEX.md` (the overlay is one-folder-per-project;
`skills/overlay/INDEX.md` is the project directory). Burying the review in a
wall of text does not count as asking.

**Presentation format (mandatory)**: reviews are HIGH-LEVEL first -- one line
per draft: `title + one-sentence summary of what it does`, then one
structured-question approval PER ITEM (approve / needs changes / show
detail / discard). Never dump full file contents at the user as the review,
and never ask for approval of things the user hasn't been shown in this
digest form. Expand a single item's full text only when they pick "show
detail". (Origin: 2026-07-13 -- the author was first asked to approve unseen
files, then buried under five full files pasted into chat.)

### Keeping project material out of the library (overrides everything above when in conflict)

The official repo is generic. Work done in a specific project must never
leak project material into it. Hard rules:

1. **Default destination is the overlay.** Any draft born while working in a
   non-dev project (anything other than the repo's own UE_Project) goes to
   `skills/overlay/` unless the user EXPLICITLY chooses (a) in the Step 5
   review. Never write such content into `skills/recipes/`, `skills/
   conventions/`, or anywhere else under git's eye on your own judgment.
2. **Scrub check before any (a) promotion.** Even with user approval, the
   recipe text must contain zero project-specific material: no project asset
   paths or names, no proprietary plugin/class/function names, no pipeline
   descriptions, no data samples. If scrubbing would gut the recipe, it
   belongs in the overlay. When in doubt, overlay -- the user can always
   promote later; un-pushing is much harder.
3. **The overlay is gitignored and must stay that way.** Never git-add,
   force-add (`git add -f`), or list overlay content in commit commands you
   hand to the user. Before composing any git commands, confirm
   `git status` shows nothing from `skills/overlay/`.

## 4. Choosing an executor

- Output must be opened and maintained by artists/level designers in the
  editor -> **bp_graph** (BP graph via AgentBridgeBPLibrary)
- Pure functionality, lives under the hood, parameterizable component ->
  **cpp** (generate a C++ class; normal code + compile workflow)
- One-off editor operation (placement / batch edit / query) -> **python**
  (straight through the bridge)

When unsure, ask the user: "who will maintain this thing later?"

## 5. Conventions (always in force)

See `conventions/`: variable rules (the instance-editable judgment),
validation loop (compile / lint / read-back), safety rails (dry-run + confirm
for destructive ops, undoable writes, level-edit consent), monitor rules
(user-facing task list, high-level granularity), BP idioms (event-driven
over polling; what belongs on Tick), and Unreal Python pitfalls
(`conventions/unreal_python.md`: Rotator argument order, engine vs editor
subsystems, engine containers and JSON, HISM instance batches, reading a
door's signature from `__doc__`). Read them before doing anything.

## 6. Be observable

The editor has a monitor window (Window > Agent Bridge Monitor). Its run
cards come from `set_plan` (MCP: `unreal_set_plan`) and the `step` tags on
every script: the executor derives each row's status from what actually
ran, you supply only the words (there is no task door to call any more).
Use `monitor_log()` for milestones. The user should never have to wonder
what you are doing or discover an edit after the fact.

Content rules live in conventions/monitor.md -- most importantly: the task
list shows the USER'S project operations only, never internal/meta work
(plugin development, skill updates, catalog scans happen silently).
