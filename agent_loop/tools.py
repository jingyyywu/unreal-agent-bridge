import json
import os
import re
import sys
import config

# The safety layer lives in bridge/ so both runtimes share it.
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "bridge"))
import executor  # noqa: E402
import catalog as _catalog  # noqa: E402   the current project's Saved/AgentBridge/catalog, asked from the editor

EXECUTOR = executor.Executor(audit_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "audit.jsonl"))


def unreal_exec(script, op_id, confirm=False, step=None, steps=None):
    result = EXECUTOR.run(script, op_id=op_id, confirm=confirm, step=steps or step)
    return json.dumps(result, ensure_ascii=False)


def set_plan(title, steps):
    """The job's title and steps for the user's Monitor card (executor.set_plan)."""
    return EXECUTOR.set_plan(title, steps)


def finish(note):
    """The model's decision that the job is done; loop.py returns the unsettled steps once, then accepts it."""
    return "job finished"


def ask_user(question):
    """The model's own verdict: it needs the user's answer (loop.py keeps the run open)."""
    return "waiting for the user's answer"

def _prop_line(p):
    """'tags (Array[Name]) rw' from the scanner's info string '(Array[Name]):  [Read-Write] ...'."""
    info = p.get("info", "")
    typ = info[1:info.find(")")] if info.startswith("(") and ")" in info else "?"
    return f"{p['name']} ({typ}) {'rw' if '[Read-Write]' in info else 'ro'}"


SMALL_CLASS = 80   # methods; at or below this the overview carries full signatures (one lookup is enough)


def catalog_lookup(class_name, filter=""):
    """Without a filter: overview of the class (parent, every property as
    'name (type) rw|ro', and for a small class every typed signature, for a
    large one every method NAME). With a filter: typed signatures of the
    methods and properties whose name contains it. (2026-09-08: a full dump of
    a large class was 3k-7k tokens resent on every later turn and properties
    were not shown at all, which is why nobody could find `tags`; names-only
    for small classes turned out to cost one turn per method, hence the
    SMALL_CLASS cut.)"""
    catalog_dir = _catalog.ensure()
    index_path = os.path.join(catalog_dir, "index.json")
    with open(index_path, encoding="utf-8") as f:
        index = json.load(f)

    entry = index["entries"].get(class_name)
    if not entry or "file" not in entry:
        hint = ""
        bare = class_name[len("Kismet"):] if class_name.startswith("Kismet") else ""
        if bare and index["entries"].get(bare):
            hint = f" The Python names drop the 'Kismet' prefix: use '{bare}'."
        return f"not found in catalog: {class_name}." + hint

    with open(os.path.join(catalog_dir, entry["file"]), encoding="utf-8") as f:
        data = json.load(f)

    name = data.get("class") or data.get("struct") or data.get("enum") or class_name
    parent = data.get("parent", "")
    methods = data.get("methods", [])
    props = data.get("properties", [])
    members = data.get("members", [])

    if filter:
        f = filter.lower()
        ms = [m for m in methods if f in m["name"].lower()]
        ps = [p for p in props if f in p["name"].lower()]
        if not ms and not ps:
            return (f"{name}: no method or property name contains '{filter}'. Call catalog_lookup('{class_name}') "
                    f"for the full list of names, or catalog_search with your intent in words.")
        lines = [f"{name} (parent: {parent}), names containing '{filter}':"]
        for p in ps:
            desc = p.get("info", "")
            desc = desc[desc.find("]") + 1:].strip() if "]" in desc else ""
            lines.append("property " + _prop_line(p) + (f"  {desc[:100]}" if desc else ""))
        for m in ms[:60]:
            lines.append(m.get("typed") or m["signature"])
        if len(ms) > 60:
            lines.append(f"... {len(ms) - 60} more methods; narrow the filter")
        return "\n".join(lines)

    small = len(methods) <= SMALL_CLASS
    lines = [f"{name} (parent: {parent}): {len(methods)} methods, {len(props)} properties. "
             + ("Full signatures below. " if small else
                "Names only; call catalog_lookup(class_name, filter='<word>') for typed signatures of the "
                "methods and properties whose name contains that word. ")
             + "ro = not assignable directly (set_editor_property may still work), rw = assignable."]
    if props:
        lines.append("properties: " + ", ".join(_prop_line(p) for p in props))
    if members:
        lines.append("members: " + ", ".join(str(m.get("name", m)) for m in members))
    if methods and small:
        lines += [m.get("typed") or m["signature"] for m in methods]
    elif methods:
        lines.append("methods: " + ", ".join(m["name"] for m in methods))
    return "\n".join(lines)


_REPO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
_RECIPE_DIRS = [os.path.join(_REPO, "skills", "recipes"), os.path.join(_REPO, "skills", "overlay")]


def read_recipe(name):
    """One recipe from the skill library by its name in recipes/INDEX.md
    (e.g. 'create_blueprint_interface'); 'INDEX' returns the index. Added
    2026-09-08: the loop had no way to read a recipe body, so models read
    them through the editor's Python with open(), 3-5 exec calls per run."""
    safe = re.sub(r"[^A-Za-z0-9_\-]", "", name or "")
    if not safe:
        return "recipe name required, e.g. read_recipe('create_blueprint_interface') or read_recipe('INDEX')"
    target = ("INDEX.md" if safe.upper() == "INDEX" else safe + ".md")
    for base in _RECIPE_DIRS:
        for root, _dirs, files in os.walk(base):
            if target in files and (target != "INDEX.md" or root == base):
                with open(os.path.join(root, target), encoding="utf-8") as f:
                    return f.read()[:12000]
    return f"no recipe named '{name}'; the names are in recipes/INDEX.md (read_recipe('INDEX'))"

    

def catalog_search(keyword):
    """Intent-based search over the method catalog (bridge/retrieval.py):
    BM25 by default, hybrid with embeddings when AGENTBRIDGE_EMBED=1."""
    import retrieval
    return retrieval.find_functions(keyword, k=10)


_EXEC_DESCRIPTION = "Run Python code inside the open Unreal editor. `import unreal` is available. PRECONDITION: every `unreal.<Class>` used in the script must already have been looked up with the catalog_lookup tool in this run, or the call is rejected without executing. Returns JSON with success, output lines, error, tier (query/mutate/destructive), and note. A script that changes the scene is NOT rolled back when it fails: everything that ran before the error stays in the level, and the result's note names the actors that were already created. Never re-run a failed script as a whole; continue from the failure with a NEW op_id that operates on those existing actors (find them by the names in the note). An op_id that succeeded, or that already created actors, is never executed again; reuse an op_id only when the note says the script failed before creating anything. DeprecationWarning lines are informational, never a failure."


def _unreal_exec_tool(confirm_mode):
    """The unreal_exec schema follows the executor's confirm mode: the confirmation
    sentence comes from executor.confirm_text, and the confirm flag exists only in
    ask mode, so the model can never read a rule the executor does not enforce."""
    props = {
        "script": {"type": "string", "description": "Python source to execute"},
        "op_id": {"type": "string", "description": "Stable name for the intent of this operation, e.g. spawn_pointlight_0_0_300 or set_intensity_PointLight_12. Reuse it when retrying the same intent."},
        "step": {"type": "integer", "description": "1-based number of the plan step (see set_plan) this script belongs to; the user's Monitor card follows it. A script without it runs but updates no row."},
        "steps": {"type": "array", "items": {"type": "integer"}, "description": "Instead of `step`, when one script completes SEVERAL plan steps: list all of them, e.g. [1, 2]. Only listed steps are marked; a step you leave out stays not started."},
    }
    if executor.confirm_param_in_schema(confirm_mode):
        props["confirm"] = {"type": "boolean", "description": "Set true only after the user explicitly approved a destructive operation (see the tool description for what counts as destructive)."}
    return {
        "type": "function",
        "function": {
            "name": "unreal_exec",
            "description": _EXEC_DESCRIPTION + " " + executor.confirm_text(confirm_mode),
            "parameters": {"type": "object", "properties": props, "required": ["script", "op_id"]},
        },
    }


TOOLS = [
    _unreal_exec_tool(EXECUTOR.confirm_mode),
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "End the job. Read the `plan` in the last result first (the status of every step, as the user sees it). If steps are still failed, not started, or handed to the user without telling them, the first finish comes back with that list so you can retry, ask, or finish again; the second finish is accepted as it is. The note is your report in the user's words: what you did, what could not be done and why.",
            "parameters": {
                "type": "object",
                "properties": {"note": {"type": "string", "description": "Your final report to the user"}},
                "required": ["note"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ask_user",
            "description": "Stop and ask the user ONE question you need answered to go on. The job stays open and the user's answer arrives as the next message. Do every possible part of the plan first; do not ask questions you do not need answered.",
            "parameters": {
                "type": "object",
                "properties": {"question": {"type": "string", "description": "One clear question"}},
                "required": ["question"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_plan",
            "description": "Declare or update the plan: the rows of the user's Monitor card. Call it BEFORE the first unreal_exec and AGAIN whenever the plan changes (the user drops a step, a step turns out impossible). Title: 3 to 6 words in the user's terms. Steps: 1 to 7 outcomes the user cares about, in order, one short sentence each; lookups and compiles are not steps. Steps are identified by their label: a step that already ran keeps its result under the same label, a new label is a new step, a step that ran is never removed, and a step you will not do is simply left out (or left not started and explained in your finish note).",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "3 to 6 words, the user's terms"},
                    "steps": {"type": "array", "items": {"type": "string"}, "description": "The steps in order, one short sentence each"}
                },
                "required": ["title", "steps"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "catalog_lookup",
            "description": "Look up one Unreal class in the catalog. Without a filter it returns the parent class, every property as 'name (type) rw|ro' and every method NAME. With a filter it returns the typed signatures of the methods and properties whose name contains that word, e.g. catalog_lookup('PointLightComponent', 'intensity'). Do both: overview first, then a filtered call for the exact signature you will use. Call this BEFORE writing code that uses a class; never guess an API from memory. Input is the exact class name without the 'unreal.' prefix.",
            "parameters": {
                "type": "object",
                "properties": {
                    "class_name": {"type": "string", "description": "Exact class name, e.g. PointLightComponent"},
                    "filter": {"type": "string", "description": "Optional word; only methods and properties whose name contains it are returned, with typed signatures"}
                },
                "required": ["class_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "catalog_search",
            "description": "Search the engine function catalog by INTENT, in plain words (e.g. 'set light intensity', 'spawn an actor at a location'). Returns the top 10 methods as 'Class.method | typed signature'. Use it first when you do not know which class or method to call; then call catalog_lookup on the class to satisfy the lookup rule before executing.",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "What you want to do, in words"}
                },
                "required": ["keyword"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_recipe",
            "description": "Read one recipe from the skill library (skills/recipes) by the name shown in recipes/INDEX.md, e.g. 'create_blueprint_interface' or 'make_blinking_light'; 'INDEX' returns the index itself. A recipe carries the exact steps, code and pitfalls for one intent: read the matching one BEFORE improvising. Never read repository files through unreal_exec.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Recipe name without folder or .md, or INDEX"}
                },
                "required": ["name"],
            },
        },
    },
]


_REGISTRY = {
    "unreal_exec": unreal_exec,
    "set_plan": set_plan,
    "finish": finish,
    "ask_user": ask_user,
    "catalog_lookup": catalog_lookup,
    "catalog_search": catalog_search,
    "read_recipe": read_recipe,
}



def dispatch(name, args):
    func = _REGISTRY.get(name)
    if func is None:
        return f"unknown tool: {name}"
    try:
        return func(**args)
    except Exception as e:
        return f"tool error in {name}: {e}"
    