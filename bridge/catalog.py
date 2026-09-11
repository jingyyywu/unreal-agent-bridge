"""
catalog.py -- where the capability catalog of the CURRENT project lives.

The catalog is per project: the plugin's bundled scanner
(`agent_bridge_scan.run()`, run inside the editor) writes it to
<Project>/Saved/AgentBridge/catalog/ (index.json, all.jsonl, classes/,
structs/, enums/, module_functions.json). Nothing on the agent side knows
that folder by itself, so this module asks the running editor for its Saved
directory once and caches the answer; the retrieval layer and the loop's
catalog_lookup both go through here. `AGENTBRIDGE_CATALOG` overrides the
lookup (a catalog copied elsewhere, or tests without an editor).

    locate()  -> path or None (no editor, no override)
    ensure()  -> path; runs the scanner through the bridge when index.json is
                 missing (about 7 s), raises when the editor cannot be reached
"""
import os
import time

import transport

ENV = "AGENTBRIDGE_CATALOG"
_INTERNAL = "# agentbridge:internal\n"     # kept out of the Monitor, like the executor's bookkeeping scripts
_LOCATE = (_INTERNAL + "import unreal, os\n"
           "print('SAVED ' + os.path.normpath(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir())))\n")
_SCAN = _INTERNAL + "import agent_bridge_scan\nprint('CATALOG ' + agent_bridge_scan.run())\n"

_cached = None


def locate(ask_editor=True):
    """The catalog folder of the current project, or None when nothing says
    where it is (no override and no editor). Cached after the first answer;
    a restarted editor with another project needs reset()."""
    global _cached
    override = os.environ.get(ENV)
    if override:
        return os.path.normpath(override)
    if _cached:
        return _cached
    if not ask_editor:
        return None
    try:
        r = transport.send(_LOCATE, timeout=5.0)
    except Exception:
        return None
    for line in r.get("output") or []:
        if line.startswith("SAVED "):
            _cached = os.path.join(line[len("SAVED "):].strip(), "AgentBridge", "catalog")
            return _cached
    return None


def reset():
    global _cached
    _cached = None


def exists(path):
    return bool(path) and os.path.exists(os.path.join(path, "index.json"))


def ensure():
    """The catalog folder, scanned first when it does not exist yet (the
    editor's Saved folder is a cache the user may wipe; SKILL.md tells the
    agent the same: a missing catalog is regenerated, never reported)."""
    path = locate()
    if path is None:
        raise RuntimeError("cannot find the project's catalog: no editor is reachable on the bridge and "
                           f"{ENV} is not set")
    if exists(path):
        return path
    if os.environ.get(ENV):
        raise RuntimeError(f"{ENV} points at {path}, which has no index.json; unset it to use the editor's project catalog")
    t0 = time.time()
    r = transport.send(_SCAN, timeout=35.0, total=300.0)
    if not r.get("success"):
        raise RuntimeError("the catalog scan failed in the editor: " + str(r.get("error", ""))[:300])
    reset()
    path = locate()
    if not exists(path):
        raise RuntimeError(f"the scanner reported success but {path} has no index.json")
    print(f"[catalog] scanned into {path} in {time.time() - t0:.0f} s")
    return path
