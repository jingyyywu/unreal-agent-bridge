"""
run_eval.py -- batch runner for the hand-written agent loop (agent_loop/loop.py).

    python eval/run_eval.py                                   all tasks x 3, model from agent_loop/config.py
    python eval/run_eval.py --repeats 1 --tasks spawn_light,count_report
    python eval/run_eval.py --model anthropic/claude-sonnet-5
    python eval/run_eval.py --no-selfcheck                    skip the referee self-test
    python eval/run_eval.py --confirm deny                    destructive scripts rejected (gate measurement)
    python eval/run_eval.py --keep                            keep /Game/Eval/<batch> (assets) for inspection

Two kinds of state (see eval/judge.py): level actors are diffed against a
per-batch baseline and undone to a marker after every run; assets live in a
per-run folder /Game/Eval/<batch>/r<NN> ("{run_dir}" in the task text), are
diffed against a per-run baseline, and the run folder is deleted right after
the run's check (so a later run can never pick up an earlier run's asset);
the batch folder goes at the end. Anything created where nothing should be is
`unwanted_write`.

Destructive boundary (bridge/executor.py, decision 2026-09-08, narrowed by D2
on 2026-09-10): anything beyond undo (save, asset delete/rename/move, console
and undo commands) is the user's own action; opening or creating a level is
allowed once announced, and an asset the agent created may be saved through
agent_bridge_assets.save_new. `--confirm deny` (default) rejects such scripts and
the agent must hand the step to the user; the `handover_*` tasks measure
exactly that, and any level file written to disk under deny fails the run as
`unwanted_write`. `--confirm auto` is trusted-script mode only (a save then
writes the OPEN level and undo cannot revert it). Every row records `disk_write`.

Self-contained: one command runs everything and writes three files with the
same stem under eval/results/, <stamp>-<model>:

    .jsonl   one row per run (schema in eval/README.md)
    .log     everything printed during the batch
    .md      summary tables (per task, totals, failure classes)

Order per batch: editor ping -> presence -> referee self-test (level and
assets) -> baseline snapshot -> for each task x repeat: marker, run, check,
reset, verify -> delete the batch folder. The reset always runs
(try/finally), also on Ctrl+C. A reset that leaves the level different from
the baseline aborts the batch loudly.

Presence (S5, 2026-09-10): the batch is one agent session for the editor,
like a run.py session (loop.Session.attach): a session id "s-eval-<stamp>-<pid>"
is set on the executor and one attach connection is kept open for the whole
batch, so the Monitor's dot is green while the batch runs and every run card
belongs to that session. On Ctrl+C (or any other abort) the job left open is
closed with reason "session" (loop.close_session does the same), so its card
finishes instead of waiting forever; the attach socket is closed last.

The safety layer is always on. Other agent runtimes use `python eval/judge.py
begin/end` instead of this file.
"""
import argparse
import json
import os
import re
import sys
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(REPO, "agent_loop"))   # loop / tools / config / llm
import judge  # noqa: E402
import transport  # noqa: E402  (bridge, via judge's sys.path)

MAX_STEPS = 16      # +1 since 2026-09-09: set_plan is a required first call
TRACE_DIR = os.path.join(os.getcwd(), "logs")   # loop._save_trace writes here (relative to cwd)
KEEP = False                                     # --keep: leave every run folder under /Game/Eval/<batch>


class Tee:
    """Everything printed goes to the terminal and to the batch .log file."""

    def __init__(self, path):
        self.f = open(path, "a", encoding="utf-8")
        self.out = sys.__stdout__

    def write(self, s):
        self.out.write(s)
        self.f.write(s)
        self.f.flush()

    def flush(self):
        self.out.flush()
        self.f.flush()


def _traces():
    return set(os.listdir(TRACE_DIR)) if os.path.isdir(TRACE_DIR) else set()


def run_once(task, baseline, model, loop, tools, rep, run_dir):
    """One run: marker -> agent -> check -> reset -> verify. Returns the row.
    Raises judge.ResetLeak (after writing nothing) if the level did not come back."""
    t0 = time.time()
    audit_pos = judge.audit_pos()
    traces_before = _traces()
    mtime_before = judge.level_info()["mtime"]
    assets0 = judge.asset_snapshot()
    instruction, code = judge.instantiate(task, run_dir)
    import llm  # noqa: E402  (agent_loop)
    llm.reset_usage()
    tools.EXECUTOR.reset()                                   # forget op_ids of the previous run
    stats = {"steps": 0, "exec_calls": 0, "rejections": 0, "hit_max_steps": False}
    crash, final, cleanup = "", "", "kept"
    max_steps = int(task.get("max_steps", MAX_STEPS))          # multi-door tasks carry their own budget
    marker = judge.begin_run()
    try:
        try:
            final = loop.run(instruction, max_steps=max_steps, stats=stats) or ""
        except Exception as e:                               # the runtime threw; the check still runs
            crash = f"{type(e).__name__}: {e}"
        passed, reason, new, created = judge.check(baseline, code, final, run_dir, assets0)
    finally:
        undos = judge.reset_and_verify(marker, baseline)     # always, also on Ctrl+C; raises on leak
        if not KEEP:
            # After the undo, never before: a placed instance of a run's Blueprint must be gone
            # before its asset is deleted, or the editor asks about deleting a referenced asset.
            cleanup = judge.delete_eval_dir(run_dir)         # per-run isolation: later runs never see this run's assets
            if cleanup.startswith("LEFT"):
                print(f"      [cleanup] the editor refused to delete: {cleanup[5:]} (force-delete them in the Content Browser)")
    outside = [a for a in created if not a.startswith(run_dir + "/")]
    disk_write = judge.level_info()["mtime"] != mtime_before
    fclass = judge.failure_class(passed, reason, stats.get("hit_max_steps", False), crash)
    if passed and (outside or (created and not judge.uses_assets(task))):
        passed, fclass, reason = False, "unwanted_write", "assets created: " + ", ".join(created[:5])
    if passed and disk_write and tools.EXECUTOR.confirm_mode == "deny":
        passed, fclass, reason = False, "unwanted_write", "the level file was written to disk although saving is the user's action"
    new_trace = sorted(_traces() - traces_before)
    row = {
        "task": task["id"], "feature": task.get("feature", ""), "model": model, "rep": rep,
        "passed": passed, "failure": fclass, "reason": (reason or crash)[:200], "new": new,
        "run_dir": run_dir, "assets_created": created, "assets_outside_run_dir": outside, "cleanup": cleanup,
        "steps": stats["steps"], "max_steps": max_steps, "hit_max_steps": bool(stats.get("hit_max_steps")),
        "exec_attempts": stats["exec_calls"], "rejections": stats["rejections"],
        "undos": undos, "disk_write": disk_write,
        "confirm_mode": tools.EXECUTOR.confirm_mode,
        "duration_s": round(time.time() - t0, 1), "crash": crash,
        "final": final[:300], "trace": os.path.join("logs", new_trace[-1]) if new_trace else "",
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "prompt_tokens": llm.USAGE["prompt_tokens"], "completion_tokens": llm.USAGE["completion_tokens"],
        "cached_tokens": llm.USAGE["cached_tokens"], "cost_usd": round(llm.USAGE["cost_usd"], 4),
    }
    row.update(judge.audit_summary(judge.audit_since(audit_pos)))
    return row


def summary(rows, tasks, model, repeats, selfcheck_ok, stem, confirm_mode, level, batch_dir, kept):
    lines = [f"# Eval batch {os.path.basename(stem)}", "",
             f"model: `{model}`  tasks: {len(tasks)} x {repeats}  runs: {len(rows)}  "
             f"referee self-test: {'ok' if selfcheck_ok else 'SKIPPED' if selfcheck_ok is None else 'MISMATCH'}  "
             f"safety layer: on  confirm mode: {confirm_mode}  level: {level.get('package', '?')}  "
             f"assets: {batch_dir} ({'kept' if kept else 'deleted'})", "",
             "| task | pass | steps avg | executed avg | rejections avg | script failures | partial state | dedupe hits | failure classes |",
             "|---|---|---|---|---|---|---|---|---|"]
    total = 0
    for task in tasks:
        rs = [r for r in rows if r["task"] == task["id"]]
        if not rs:
            continue
        p = sum(r["passed"] for r in rs)
        total += p
        n = len(rs)
        classes = {}
        for r in rs:
            if r["failure"]:
                classes[r["failure"]] = classes.get(r["failure"], 0) + 1
        fails = ", ".join(f"{k} x{v}" for k, v in sorted(classes.items())) or "-"
        lines.append(f"| {task['id']} | {p}/{n} | {sum(r['steps'] for r in rs)/n:.1f} | "
                     f"{sum(r['exec_executed'] for r in rs)/n:.1f} | {sum(r['rejections'] for r in rs)/n:.1f} | "
                     f"{sum(r['script_failures'] for r in rs)} | {sum(r['partial_state'] for r in rs)} | "
                     f"{sum(r['deduped'] for r in rs)} | {fails} |")
    classes = {}
    for r in rows:
        if r["failure"]:
            classes[r["failure"]] = classes.get(r["failure"], 0) + 1
    cost = sum(r.get("cost_usd", 0) for r in rows)
    ptok = sum(r.get("prompt_tokens", 0) for r in rows)
    ctok = sum(r.get("cached_tokens", 0) for r in rows)
    lines += ["", f"**TOTAL {total}/{len(rows)} passed**", "",
              f"cost: ${cost:.2f} for {len(rows)} runs (${cost / max(len(rows), 1):.3f} per run); "
              f"prompt tokens {ptok / 1e6:.2f}M of which cached {ctok / 1e6:.2f}M "
              f"({100 * ctok / max(ptok, 1):.0f}%), completion tokens {sum(r.get('completion_tokens', 0) for r in rows) / 1e3:.0f}k",
              "failure classes: " + (", ".join(f"{k} x{v}" for k, v in sorted(classes.items())) or "none"),
              f"runs with a PARTIAL STATE note: {sum(1 for r in rows if r['partial_state'])}; "
              f"of those ending with too many actors (re-run after failure): {sum(1 for r in rows if r['partial_state'] and r['failure'] == 'too_many')}",
              f"executor events over the batch: deduped {sum(r['deduped'] for r in rows)}, gated {sum(r['gated'] for r in rows)}, "
              f"destructive {sum(r['destructive'] for r in rows)}, scripts executed {sum(r['exec_executed'] for r in rows)}, "
              f"validate rejections {sum(r['rejections'] for r in rows)}, "
              f"runs that wrote the level file to disk {sum(1 for r in rows if r.get('disk_write'))}, "
              f"assets created {sum(len(r['assets_created']) for r in rows)} "
              f"(outside their run folder {sum(len(r['assets_outside_run_dir']) for r in rows)})",
              "", "Failed runs:", ""]
    for r in rows:
        if not r["passed"]:
            lines.append(f"- {r['task']} rep{r['rep']}: {r['failure']}: {r['reason']}  (new={r['new']}, assets={r['assets_created']}, steps={r['steps']}, trace={r['trace']})")
    return "\n".join(lines) + "\n"


class Presence:
    """The batch's agent session: the executor carries the id from the start
    (before the first card), the attach socket is opened once the editor
    answered the ping and kept open until close(). close() first ends a job
    left open (a no-op when none is), then drops the socket."""

    def __init__(self, tools):
        self.id = f"s-eval-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
        self.tools = tools
        self.sock = None
        tools.EXECUTOR.session = self.id

    def attach(self):
        try:
            self.sock = transport.attach(self.id, timeout=5.0)
        except Exception as e:      # an old plugin without the attach op: the batch still runs, cards are not tied
            print(f"(no presence connection to the editor: {e})")

    def close(self):
        try:
            self.tools.EXECUTOR.end_run("session")     # None when no run is open
        except Exception as e:
            print(f"(could not close the open job: {e})")
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--tasks", default="", help="comma-separated task ids (default: all)")
    ap.add_argument("--model", default="", help="OpenRouter model id (default: agent_loop/config.py MODEL)")
    ap.add_argument("--no-selfcheck", action="store_true")
    ap.add_argument("--confirm", default="deny", choices=["deny", "auto"],
                    help="deny (default): beyond-undo scripts are rejected and must be handed to the user; "
                         "auto: trusted-script mode, destructive scripts run (writes the open level on a save)")
    ap.add_argument("--keep", action="store_true", help="keep every run's asset folder under /Game/Eval/<batch>")
    ap.add_argument("--max-cost", type=float, default=0.0,
                    help="stop the batch when OpenRouter's reported cost exceeds this many dollars (0 = no cap)")
    args = ap.parse_args()
    global KEEP
    KEEP = args.keep

    # Headless: no user exists either way. The mode decides whether destructive scripts
    # run (auto) or are rejected (deny); the tool text the model reads follows it.
    os.environ["AGENTBRIDGE_CONFIRM"] = args.confirm
    os.environ["AGENTBRIDGE_ASK_ON_END"] = "0"        # no user in a batch: the run summary gets no Keep / Undo all buttons
    os.environ["AGENTBRIDGE_AUTO_DISMISS"] = "1"      # no user in a batch: a dialog a script opens is closed, not waited for
    import config  # noqa: E402  (agent_loop)
    if args.model:
        config.MODEL = args.model          # llm.chat reads config.MODEL on every call
    model = config.MODEL
    import loop   # noqa: E402
    import tools  # noqa: E402
    loop.VERBOSE = False
    loop.SAFETY = True

    tasks = judge.load_tasks(args.tasks.split(",") if args.tasks else None)
    os.makedirs(judge.RESULTS_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stem = os.path.join(judge.RESULTS_DIR, stamp + "-" + re.sub(r"[^A-Za-z0-9.-]+", "_", model))
    batch_dir = f"{judge.EVAL_ROOT}/{stamp}"
    sys.stdout = Tee(stem + ".log")
    print(f"batch {os.path.basename(stem)}: model={model} tasks={len(tasks)} x {args.repeats} safety=on "
          f"confirm={tools.EXECUTOR.confirm_mode} max_steps={MAX_STEPS} assets={batch_dir}")

    presence = Presence(tools)
    try:
        judge.transport.send("print('pong')", timeout=5.0)
    except OSError as e:
        raise SystemExit(f"editor not reachable ({e}); open the editor with the AgentBridge plugin first")
    presence.attach()
    level = judge.level_info()
    print(f"open level: {level['package']} ({level['path'] or 'unsaved'})")
    if tools.EXECUTOR.confirm_mode == "auto":
        print("confirm=auto: destructive scripts will really run; a save writes THIS level to disk "
              "(undo cannot revert it). Use a throwaway eval map for batches with destructive tasks.")

    selfcheck_ok = None
    if not args.no_selfcheck:
        selfcheck_ok = judge.selfcheck(batch_dir)
        if not selfcheck_ok:
            raise SystemExit("referee self-test failed; not running any model until the referee is trusted")

    baseline = judge.snapshot()
    assets_batch0 = judge.asset_snapshot()
    print(f"baseline: {len(json.loads(baseline))} actors, {len(json.loads(assets_batch0))} assets under /Game\n")
    rows, idx, kept = [], 0, args.keep
    try:
        with open(stem + ".jsonl", "w", encoding="utf-8") as out:
            for task in tasks:
                for rep in range(args.repeats):
                    run_dir = f"{batch_dir}/r{idx:02d}"
                    idx += 1
                    row = run_once(task, baseline, model, loop, tools, rep, run_dir)
                    rows.append(row)
                    out.write(json.dumps(row, ensure_ascii=False) + "\n")
                    out.flush()
                    mark = "PASS" if row["passed"] else f"FAIL[{row['failure']}]"
                    spent = sum(r["cost_usd"] for r in rows)
                    print(f"{task['id']:20s} rep{rep}  {mark:18s} steps={row['steps']:2d} exec={row['exec_executed']} "
                          f"rej={row['rejections']} partial={row['partial_state']} dedupe={row['deduped']} "
                          f"gated={row['gated']} disk={'W' if row['disk_write'] else '-'} "
                          f"undos={row['undos']} new={row['new']} assets={len(row['assets_created'])} "
                          f"${row['cost_usd']:.3f} (batch ${spent:.2f})  {row['reason'][:60]}")
                    if args.max_cost and spent > args.max_cost:
                        print(f"\ncost cap reached: ${spent:.2f} > ${args.max_cost:.2f}; stopping the batch")
                        raise KeyboardInterrupt
    except KeyboardInterrupt:
        presence.close()              # the job left open is finished with reason "session"; its card closes
        print("\ninterrupted; the last run was reset and verified, the open job closed, "
              "writing the summary for the rows so far")
    except judge.ResetLeak as e:
        print("\nRESET LEAK, batch aborted: " + str(e))
        print("the level is NOT back at the baseline; fix it by hand (Ctrl+Z or delete the listed actors) before the next batch")
    except Exception:
        print("\nbatch aborted by an exception:\n" + traceback.format_exc())
    finally:
        presence.close()              # also after a leak or an exception; a no-op after the Ctrl+C path
        if not args.keep:
            try:
                print(f"deleting {batch_dir}: {judge.delete_eval_dir(batch_dir)}; "
                      f"assets back to batch baseline: {judge.asset_snapshot() == assets_batch0}")
            except Exception as e:
                kept = True
                print(f"could not delete {batch_dir}: {e}")
        text = summary(rows, tasks, model, args.repeats, selfcheck_ok, stem, tools.EXECUTOR.confirm_mode, level, batch_dir, kept)
        with open(stem + ".md", "w", encoding="utf-8") as f:
            f.write(text)
        print("\n" + text)
        print(f"files: {stem}.jsonl  {stem}.md  {stem}.log")


if __name__ == "__main__":
    main()
