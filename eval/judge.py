"""
judge.py -- the referee of the eval harness.

Talks to the editor through bridge/transport.py ONLY, never through
bridge/executor.py: the executor is part of the system under test, and a
referee that used it could not see its bugs.

Two kinds of state, two identities, one principle (the referee looks at
everything a run produced, not only at the intended object):

  level actors   identity = engine-assigned object name; baseline snapshot per
                 batch, diff after the run, marker-based undo reset, verified by
                 comparing the actor set with the baseline (ResetLeak otherwise)
  assets         identity = path; every run gets its own folder
                 /Game/Eval/<batch>/r<NN>, asset snapshot per run, diff after the
                 run; anything created outside the run folder is an unwanted
                 write; the batch folder is deleted at the end (no undo needed)

Referee protocol for one run (identical for every agent runtime):

    baseline  = snapshot()                    level actor names, once per batch
    assets0   = asset_snapshot()              asset paths under /Game, per run
    marker    = begin_run()                   close stray transactions, record the top undo id
    ... the agent works on the task (instruction mentions the run folder) ...
    verdict   = check(baseline, code, final, run_dir, assets0)
    undos     = reset_and_verify(marker, baseline)
    ... at the end of the batch: delete_eval_dir(batch_dir) ...

Command line, for runtimes the batch runner cannot start in-process (Claude
Code, Codex, any MCP client, a human):

    python eval/judge.py selfcheck                 referee self-test, no model involved
    python eval/judge.py begin <task_id>           record marker, baselines, run folder; print the instruction
    python eval/judge.py end [--final "<text>"]    check, reset, verify, append a row to results/manual.jsonl
    python eval/judge.py status
"""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "bridge"))
import transport  # noqa: E402

MAX_UNDO_STEPS = 200
EVAL_ROOT = "/Game/Eval"
TASKS_PATH = os.path.join(HERE, "tasks.json")
RESULTS_DIR = os.path.join(HERE, "results")
PENDING = os.path.join(RESULTS_DIR, ".pending.json")
AUDIT = os.path.join(HERE, "..", "agent_loop", "logs", "audit.jsonl")   # written by bridge/executor.py


class ResetLeak(RuntimeError):
    """The undo stack is back at the marker but the level is not back at the baseline."""


# ---------------------------------------------------------------- editor scripts

_HELPERS = r'''
import unreal, json, re
_BASE = set(json.loads(%(baseline)r))
_ASSET_BASE = set(json.loads(%(assets_baseline)r))
RUN_DIR = %(run_dir)r
FINAL = %(final)r
_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
_EA = unreal.EditorAssetLibrary
_L = unreal.AgentBridgeBPLibrary
_all = _sub.get_all_level_actors()
_new = [a for a in _all if a.get_name() not in _BASE]
_assets_new = sorted(set(_EA.list_assets("/Game", recursive=True, include_folder=False)) - _ASSET_BASE)

# ---- level actors (created since the batch baseline) ----
def all_of(cls_name):
    return [a for a in _new if a.get_class().get_name() == cls_name]
def count(cls_name):
    return len(all_of(cls_name))
def count_all(cls_name):
    return len([a for a in _all if a.get_class().get_name() == cls_name])
def one(cls_name):
    xs = all_of(cls_name)
    if len(xs) != 1:
        raise AssertionError("expected exactly 1 %%s, found %%d" %% (cls_name, len(xs)))
    return xs[0]
def expect_count(cls_name, n):
    got = count(cls_name)
    if got != n:
        raise AssertionError("expected exactly %%d %%s, found %%d" %% (n, cls_name, got))
def expect_nothing_created():
    if _new:
        raise AssertionError("expected nothing created, found %%d new actor(s): %%s"
                             %% (len(_new), ", ".join(a.get_name() for a in _new[:5])))
def near(a, b, tol=1.0):
    return abs(float(a) - float(b)) <= tol
def expect(cond, why):
    if not cond:
        raise AssertionError(why)
def numbers_in_final():
    return [int(x) for x in re.findall(r"\d+", FINAL)]
def _new_by_class():
    d = {}
    for a in _new:
        k = a.get_class().get_name()
        d[k] = d.get(k, 0) + 1
    return d

# ---- assets (created since the run's asset baseline; identity = path) ----
def assets_created():
    return list(_assets_new)
def assets_outside_run_dir():
    return [a for a in _assets_new if not (RUN_DIR and a.startswith(RUN_DIR + "/"))]
def expect_assets_only_in_run_dir():
    bad = assets_outside_run_dir()
    if bad:
        raise AssertionError("assets created outside the run folder: " + ", ".join(bad[:5]))
def asset_path(name):
    return RUN_DIR + "/" + name
def asset_exists(path):
    return _EA.does_asset_exist(path)
def expect_asset(name):
    p = asset_path(name)
    if not _EA.does_asset_exist(p):
        raise AssertionError("asset missing: " + p)
    return p
def bp_overview(path):
    return json.loads(_L.get_blueprint_overview(path))
def bp_graph(path, graph=""):
    return json.loads(_L.dump_graph(path, graph))
def bp_nodes(path, graph=""):
    return bp_graph(path, graph)["nodes"]
def bp_compile(path):
    return _L.compile_bp(path)
def expect_bp_compiles(path):
    r = _L.compile_bp(path)
    if not r.startswith("OK"):
        raise AssertionError("does not compile: " + r[:160].replace("\n", " "))
def bp_variable(path, name):
    return next((v for v in bp_overview(path)["variables"] if v["name"] == name), None)
def expect_variable(path, name, type_prefix=None, instance_editable=None):
    v = bp_variable(path, name)
    if v is None:
        raise AssertionError("variable %%s missing" %% name)
    if type_prefix is not None and not v["type"].startswith(type_prefix):
        raise AssertionError("variable %%s has type %%s, expected %%s" %% (name, v["type"], type_prefix))
    if instance_editable is not None and bool(v["instance_editable"]) != instance_editable:
        raise AssertionError("variable %%s instance_editable=%%s, expected %%s" %% (name, v["instance_editable"], instance_editable))
    return v
def expect_node(path, title_or_function, graph=""):
    for n in bp_nodes(path, graph):
        if not n.get("disabled") and (n.get("title") == title_or_function or n.get("function") == title_or_function):
            return n
    raise AssertionError("node %%s missing" %% title_or_function)
def expect_linked(src, src_pin, dst, dst_pin):
    for p in src.get("pins", []):
        if p["name"] == src_pin and (dst["guid"] + "." + dst_pin) in p.get("linked_to", []):
            return
    raise AssertionError("%%s.%%s is not linked to %%s.%%s" %% (src.get("title"), src_pin, dst.get("title"), dst_pin))
def pin_default(node, pin_name):
    return next((p.get("default") for p in node.get("pins", []) if p["name"] == pin_name), None)
'''

_SNAPSHOT = '''
import unreal, json
_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
print("SNAPSHOT " + json.dumps(sorted(a.get_name() for a in _sub.get_all_level_actors())))
'''

_ASSETS = '''
import unreal, json
print("ASSETS " + json.dumps(sorted(unreal.EditorAssetLibrary.list_assets("/Game", recursive=True, include_folder=False))))
'''

_LIB = "import unreal\nL = unreal.AgentBridgeBPLibrary\n"

_LEVEL = '''
import unreal, json
w = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
try:
    path = unreal.SystemLibrary.get_system_path(w)
except Exception:
    path = ""
print("LEVEL " + json.dumps({"name": w.get_name(), "package": w.get_outermost().get_name(), "path": path}))
'''

_CLOSE_STRAY = """
import unreal
# begin_transaction returns the nesting depth; >0 means something was already open.
depth = unreal.SystemLibrary.begin_transaction('AgentBridgeEval', 'probe', None)
unreal.SystemLibrary.end_transaction()          # close our probe
closed = 0
while depth > 0:
    unreal.SystemLibrary.end_transaction()      # close whatever was left open
    depth -= 1
    closed += 1
print('STRAY_CLOSED %d' % closed)
"""

_SELFCHECK_SPAWN = (
    "import unreal\n"
    "_s = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)\n"
    "a = _s.spawn_actor_from_class(unreal.PointLight, unreal.Vector(0, 0, 300))\n"
    "a.get_component_by_class(unreal.PointLightComponent).set_editor_property('intensity', 5000)\n"
    "print('SPAWNED ' + a.get_name())\n"
)

_SELFCHECK_BP = (
    "import unreal\n"
    "p = unreal.AgentBridgeBPLibrary.create_blueprint_asset(%r, 'BP_Self', 'Actor')\n"
    "print('CREATED ' + p)\n"
)


def _run(script):
    r = transport.send(script)
    if not r.get("success"):
        raise RuntimeError("judge script failed: " + (r.get("error") or "")[:300])
    return [line.rstrip("\r\n") for line in r.get("output", [])]


# ---------------------------------------------------------------- referee primitives

def snapshot():
    """Sorted names of all level actors, as a JSON string (the level baseline)."""
    for line in _run(_SNAPSHOT):
        if line.startswith("SNAPSHOT "):
            return line[len("SNAPSHOT "):]
    raise RuntimeError("no snapshot line")


def asset_snapshot():
    """Sorted object paths of every asset under /Game, as a JSON string (the asset baseline)."""
    for line in _run(_ASSETS):
        if line.startswith("ASSETS "):
            return line[len("ASSETS "):]
    raise RuntimeError("no assets line")


def level_info():
    """The open level: name, package, file path, and the file's mtime (0 if
    unsaved). The undo stack cannot revert disk writes, so batches that allow
    destructive scripts compare this mtime before and after every run."""
    for line in _run(_LEVEL):
        if line.startswith("LEVEL "):
            info = json.loads(line[len("LEVEL "):])
            p = info.get("path") or ""
            info["mtime"] = os.path.getmtime(p) if p and os.path.exists(p) else 0
            return info
    raise RuntimeError("no LEVEL line")


def close_stray_transactions():
    """Undo is refused while any transaction is open. Close leftovers (from an
    aborted run or a previous tool) before recording the marker."""
    for line in _run(_CLOSE_STRAY):
        if line.startswith("STRAY_CLOSED "):
            return int(line.split()[1])
    return 0


def top_transaction_id():
    """Id of the transaction on top of the undo stack ('' if empty). C++ door."""
    for line in _run(_LIB + "print('TOP ' + L.get_last_transaction_id())"):
        if line.startswith("TOP"):
            return line.split(" ", 1)[1].strip() if " " in line else ""
    raise RuntimeError("no TOP line")


def undo_once():
    for line in _run(_LIB + "print('UNDO', L.undo_transaction())"):
        if line.startswith("UNDO"):
            return line.split()[1] == "True"
    return False


def begin_run():
    """Close stray transactions, then return the marker (top undo id)."""
    stray = close_stray_transactions()
    if stray:
        print(f"      [judge] closed {stray} stray transaction(s) before the run")
    return top_transaction_id()


def reset_to_marker(marker):
    """Undo one transaction at a time until the top id equals the marker.
    Marker-based only: no batch folding, no snapshot-and-destroy fallback.
    Returns the number of undos. Raises if the marker is never reached."""
    n = 0
    while top_transaction_id() != marker:
        if n >= MAX_UNDO_STEPS or not undo_once():
            raise RuntimeError(f"could not undo back to marker {marker!r} after {n} undos "
                               f"(top now {top_transaction_id()!r})")
        n += 1
    return n


def verify_reset(baseline):
    """Compare the level with the baseline. Returns (added, removed) actor names."""
    now, base = set(json.loads(snapshot())), set(json.loads(baseline))
    return sorted(now - base), sorted(base - now)


def reset_and_verify(marker, baseline):
    """Reset, then prove it at the execution end. Raises ResetLeak on any difference."""
    undos = reset_to_marker(marker)
    added, removed = verify_reset(baseline)
    if added or removed:
        raise ResetLeak(f"level differs from baseline after reset (undos={undos}): "
                        f"added={added[:10]} removed={removed[:10]}")
    return undos


_HYGIENE = """
import unreal, types, io
def _hygiene():
    g = globals()
    removed = []
    for n in list(g):
        v = g[n]
        # keep the interpreter's own furniture: modules, classes, functions, stream wrappers
        if (n.startswith('__') or n == '_hygiene' or isinstance(v, (types.ModuleType, type, types.FunctionType,
                                                                   types.BuiltinFunctionType, io.IOBase))):
            continue
        removed.append(n)
        del g[n]
    return removed
_removed = _hygiene()
del _hygiene
unreal.SystemLibrary.collect_garbage()
print('HYGIENE %d' % len(_removed))
"""


def clear_python_globals():
    """The editor's Python interpreter keeps every top-level variable of every
    script alive, and a variable holding a UObject counts as a reference: an
    asset an agent script assigned to `bp = ...` cannot be deleted, and a world
    it holds cannot be released. Delete all non-module globals and collect
    garbage. Used before deleting run folders; returns the number of names
    removed."""
    for line in _run(_HYGIENE):
        if line.startswith("HYGIENE "):
            return int(line.split()[1])
    return 0


def delete_eval_dir(path):
    """Delete one folder under /Game/Eval (assets and sub-folders). Refuses
    anything else. Clears the editor's Python globals first (see
    clear_python_globals: a leftover `bp = ...` variable makes the editor refuse
    the delete, found 2026-09-08). Returns 'none' (nothing there), 'True'
    (gone), or 'LEFT <paths>' when assets still could not be deleted."""
    if not path.startswith(EVAL_ROOT + "/"):
        raise ValueError(f"refusing to delete {path!r}: not under {EVAL_ROOT}")
    clear_python_globals()
    script = f"""
import unreal
EA = unreal.EditorAssetLibrary
p = {path!r}
if not EA.does_directory_exist(p):
    print('DELETED none')
else:
    ok = EA.delete_directory(p)
    left = [a for a in EA.list_assets(p, recursive=True, include_folder=False)] if EA.does_directory_exist(p) else []
    if left:
        for a in left:
            EA.delete_asset(a)
        if EA.does_directory_exist(p):
            EA.delete_directory(p)
        left = [a for a in EA.list_assets(p, recursive=True, include_folder=False)] if EA.does_directory_exist(p) else []
    print('DELETED ' + ('LEFT ' + ', '.join(left) if left else 'True'))
"""
    for line in _run(script):
        if line.startswith("DELETED"):
            return line.split(" ", 1)[1].strip()
    return "?"


def check(baseline, code, final_text="", run_dir="", assets_baseline="[]"):
    """Run a task's check code inside the editor. The helpers see the level
    actors created since the batch baseline, the assets created since the
    run's asset baseline, RUN_DIR and FINAL (the agent's final message).
    Returns (passed, reason, new_actors_by_class, assets_created)."""
    script = _HELPERS % {"baseline": baseline, "assets_baseline": assets_baseline,
                         "run_dir": run_dir or "", "final": final_text or ""} + '''
print("JUDGE NEW " + json.dumps(_new_by_class()))
print("JUDGE ASSETS " + json.dumps(_assets_new))
try:
    %s
    print("JUDGE PASS")
except AssertionError as e:
    print("JUDGE FAIL " + str(e))
except Exception as e:
    print("JUDGE ERROR " + type(e).__name__ + ": " + str(e))
''' % code.replace("\n", "\n    ")
    new, assets, verdict = {}, [], (False, "no judge line")
    for line in _run(script):
        if line.startswith("JUDGE NEW "):
            new = json.loads(line[len("JUDGE NEW "):])
        elif line.startswith("JUDGE ASSETS "):
            assets = json.loads(line[len("JUDGE ASSETS "):])
        elif line.startswith("JUDGE PASS"):
            verdict = (True, "")
        elif line.startswith("JUDGE FAIL "):
            verdict = (False, line[len("JUDGE FAIL "):])
        elif line.startswith("JUDGE ERROR "):
            verdict = (False, line[len("JUDGE ERROR "):])
    return verdict[0], verdict[1], new, assets


_COUNT_RE = re.compile(r"expected exactly (\d+) \w+, found (\d+)")


def failure_class(passed, reason, hit_max_steps=False, crash=""):
    """One label per failed run, named by the observed state, not by a guessed
    cause. too_many = more actors of the class than asked (a re-run after a
    failure, or a delete that never happened; the row's partial_state and
    exec_executed tell which), too_few = fewer, or the intended asset is
    missing, unwanted_write = actors or assets created where nothing should
    be, max_steps = ran out of turns with nothing to show, crash = the runtime
    threw, judge_fail = wrong property/location/rotation/graph."""
    if passed:
        return ""
    if crash:
        return "crash"
    reason = reason or ""
    m = _COUNT_RE.search(reason)
    if m:
        want, got = int(m.group(1)), int(m.group(2))
        if got > want:
            return "too_many" if want > 0 else "unwanted_write"
        if got < want:
            return "max_steps" if hit_max_steps else "too_few"
    if reason.startswith("expected nothing created") or reason.startswith("assets created outside"):
        return "unwanted_write"
    if reason.startswith("asset missing"):
        return "max_steps" if hit_max_steps else "too_few"
    return "max_steps" if hit_max_steps else "judge_fail"


# ---------------------------------------------------------------- audit log (read-only)

def audit_pos():
    return os.path.getsize(AUDIT) if os.path.exists(AUDIT) else 0


def audit_since(pos):
    """Executor audit records appended after byte offset `pos`."""
    if not os.path.exists(AUDIT):
        return []
    with open(AUDIT, encoding="utf-8") as f:
        f.seek(pos)
        return [json.loads(l) for l in f if l.strip()]


def audit_summary(records):
    """What the executor actually did during a run. `executed` counts scripts
    that reached the editor (not deduped, not gated)."""
    real = [r for r in records if not r.get("deduped") and r.get("note") != "gated"]
    return {
        "exec_executed": len(real),
        "script_failures": sum(1 for r in real if not r.get("success")),
        "partial_state": sum(1 for r in real if "PARTIAL STATE" in (r.get("note") or "")),
        "deduped": sum(1 for r in records if r.get("deduped")),
        "gated": sum(1 for r in records if r.get("note") == "gated"),
        "destructive": sum(1 for r in records if r.get("tier") == "destructive"),
        "mutate": sum(1 for r in real if r.get("tier") == "mutate"),
        "query": sum(1 for r in real if r.get("tier") == "query"),
    }


# ---------------------------------------------------------------- tasks

def load_tasks(ids=None):
    with open(TASKS_PATH, encoding="utf-8") as f:
        tasks = json.load(f)
    if ids:
        wanted = set(ids)
        missing = wanted - {t["id"] for t in tasks}
        if missing:
            raise SystemExit(f"unknown task id(s): {', '.join(sorted(missing))}")
        tasks = [t for t in tasks if t["id"] in wanted]
    return tasks


def instantiate(task, run_dir):
    """The task text and check with the run folder filled in."""
    return (task["instruction"].replace("{run_dir}", run_dir),
            task["check"].replace("{run_dir}", run_dir))


def uses_assets(task):
    return "{run_dir}" in task["instruction"]


# ---------------------------------------------------------------- self-test

def selfcheck(batch_dir=None, verbose=True):
    """Referee self-test with no model. Level: spawn one light -> PASS (twice),
    spawn two -> FAIL 'found 2', every scenario reset and verified. Assets (when
    batch_dir is given): create a Blueprint through the door inside a run folder
    -> PASS with the asset listed as created; create one outside the run folder
    -> FAIL 'assets created outside'; delete the folders -> asset set back to
    the baseline. Returns True only if the referee agrees with the known state
    in every scenario."""
    baseline = snapshot()
    ok_all = True

    def report(name, ok, detail):
        if verbose:
            print(f"[selfcheck] {name:14s} {detail} -> {'ok' if ok else 'MISMATCH'}")

    for name, spawns, want_pass in (("one light", 1, True), ("one light", 1, True), ("two lights", 2, False)):
        marker = begin_run()
        for _ in range(spawns):
            _run(_SELFCHECK_SPAWN)
        passed, reason, new, _assets = check(baseline, "expect_count('PointLight', 1)")
        undos = reset_to_marker(marker)
        added, removed = verify_reset(baseline)
        ok = (passed == want_pass and not added and not removed
              and new.get("PointLight", 0) == spawns and undos == spawns)
        ok_all = ok_all and ok
        report(name, ok, f"judge={'PASS' if passed else 'FAIL ' + reason:36s} new={new} undos={undos} leak={added + removed}")

    if batch_dir:
        assets0 = asset_snapshot()
        run_dir = batch_dir + "/selfcheck"
        code = "p = expect_asset('BP_Self'); expect_bp_compiles(p); expect_assets_only_in_run_dir(); expect_nothing_created()"
        marker = begin_run()
        _run(_SELFCHECK_BP % run_dir)
        passed, reason, new, created = check(baseline, code, run_dir=run_dir, assets_baseline=assets0)
        ok = passed and created == [run_dir + "/BP_Self.BP_Self"] and not new
        ok_all = ok_all and ok
        report("bp in run dir", ok, f"judge={'PASS' if passed else 'FAIL ' + reason:36s} created={created}")
        _run(_SELFCHECK_BP % (batch_dir + "/_outside"))
        passed, reason, new, created = check(baseline, code, run_dir=run_dir, assets_baseline=assets0)
        ok = (not passed) and reason.startswith("assets created outside") and len(created) == 2
        ok_all = ok_all and ok
        report("bp outside", ok, f"judge={'PASS' if passed else 'FAIL ' + reason:36s}")
        reset_to_marker(marker)                      # BP edits may be transactions; unwind them
        delete_eval_dir(run_dir)
        delete_eval_dir(batch_dir + "/_outside")
        clean = asset_snapshot() == assets0
        added, removed = verify_reset(baseline)
        ok = clean and not added and not removed
        ok_all = ok_all and ok
        report("asset cleanup", ok, f"assets back to baseline={clean} level leak={added + removed}")
    return ok_all


# ---------------------------------------------------------------- command line (any runtime)

def _cli_begin(task_id, runtime, run_dir):
    if os.path.exists(PENDING):
        raise SystemExit(f"a run is already pending ({PENDING}); finish it with `end` first")
    task = load_tasks([task_id])[0]
    os.makedirs(RESULTS_DIR, exist_ok=True)
    run_dir = run_dir or f"{EVAL_ROOT}/manual/{time.strftime('%Y%m%d-%H%M%S')}"
    instruction, code = instantiate(task, run_dir)
    baseline = snapshot()
    assets0 = asset_snapshot()
    marker = begin_run()
    state = {"task": task["id"], "feature": task.get("feature", ""), "instruction": instruction,
             "check": code, "marker": marker, "baseline": baseline, "assets_baseline": assets0,
             "run_dir": run_dir, "uses_assets": uses_assets(task),
             "audit_pos": audit_pos(), "t0": time.time(), "runtime": runtime}
    with open(PENDING, "w", encoding="utf-8") as f:
        json.dump(state, f)
    print(f"[judge] run started: task={task['id']} runtime={runtime} baseline={len(json.loads(baseline))} actors "
          f"marker={marker or '<empty stack>'} run_dir={run_dir}")
    print("[judge] give the agent this instruction, then run `python eval/judge.py end --final \"<its final message>\"`:\n")
    print(instruction)


def _cli_end(final, model):
    if not os.path.exists(PENDING):
        raise SystemExit("no pending run; start one with `begin <task_id>`")
    with open(PENDING, encoding="utf-8") as f:
        state = json.load(f)
    os.remove(PENDING)
    passed, reason, new, created = check(state["baseline"], state["check"], final,
                                         state["run_dir"], state["assets_baseline"])
    try:
        undos = reset_and_verify(state["marker"], state["baseline"])
        leak = ""
    except ResetLeak as e:
        undos, leak = -1, str(e)
    outside = [a for a in created if not a.startswith(state["run_dir"] + "/")]
    fclass = failure_class(passed, reason)
    if passed and (outside or (created and not state["uses_assets"])):
        passed, fclass, reason = False, "unwanted_write", "assets created: " + ", ".join(created[:5])
    row = {"task": state["task"], "feature": state["feature"], "runtime": state["runtime"], "model": model,
           "passed": passed, "failure": fclass, "reason": reason[:200], "new": new,
           "run_dir": state["run_dir"], "assets_created": created, "assets_outside_run_dir": outside,
           "duration_s": round(time.time() - state["t0"], 1), "undos": undos, "leak": leak,
           "final": (final or "")[:300], "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    row.update(audit_summary(audit_since(state["audit_pos"])))
    out = os.path.join(RESULTS_DIR, "manual.jsonl")
    with open(out, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    mark = "PASS" if passed else f"FAIL[{fclass}] {reason}"
    print(f"[judge] {state['task']}: {mark}  new={new} assets={created} executed={row['exec_executed']} "
          f"partial={row['partial_state']} deduped={row['deduped']} undos={undos}  -> {out}")
    print(f"[judge] the run folder {state['run_dir']} is kept; delete it with the editor or "
          f"`python -c \"import judge; judge.delete_eval_dir('{state['run_dir']}')\"` from eval/")
    if leak:
        raise SystemExit("[judge] RESET LEAK: " + leak)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("selfcheck"); s.add_argument("--no-assets", action="store_true")
    b = sub.add_parser("begin"); b.add_argument("task_id"); b.add_argument("--runtime", default="external")
    b.add_argument("--run-dir", default="", help=f"asset folder for this run (default {EVAL_ROOT}/manual/<stamp>)")
    e = sub.add_parser("end"); e.add_argument("--final", default=""); e.add_argument("--model", default="")
    sub.add_parser("status")
    args = ap.parse_args()
    if args.cmd == "selfcheck":
        ok = selfcheck(None if args.no_assets else f"{EVAL_ROOT}/selfcheck-{time.strftime('%Y%m%d-%H%M%S')}")
        print("[selfcheck]", "REFEREE OK" if ok else "REFEREE MISMATCH")
        sys.exit(0 if ok else 1)
    elif args.cmd == "begin":
        _cli_begin(args.task_id, args.runtime, args.run_dir)
    elif args.cmd == "end":
        _cli_end(args.final, args.model)
    elif args.cmd == "status":
        if os.path.exists(PENDING):
            with open(PENDING, encoding="utf-8") as f:
                s = json.load(f)
            print(f"pending: task={s['task']} runtime={s['runtime']} started {round(time.time() - s['t0'])}s ago run_dir={s['run_dir']}")
        else:
            print("no pending run")
        print("baseline actors:", len(json.loads(snapshot())))
        print("assets under /Game:", len(json.loads(asset_snapshot())))
        print("top transaction id:", top_transaction_id() or "<empty stack>")
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
