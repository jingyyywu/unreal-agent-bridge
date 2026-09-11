# Recipe: extend_interface_across_implementors

**Intent**: add a function to a Blueprint Interface AND implement it across
every BP that implements the interface -- the canonical coordinated
multi-asset ("ripple") edit.
**Applies when**: any soft-reference system edit that fans out from one asset.
The same shape works for other ripple edits; the discovery step is identical.
**Executor**: python + bridge (mixed).
**Born from**: 2026-07-13. Verified live: 1 interface + 2 implementors,
all compiled, single undo batch.
**Status**: verified (promoted 2026-07-13)

## Steps (this recipe IS the complex-edit protocol, instantiated)

1. **Blast radius**: analyze_impact on the interface package -> referencer
   list = the implementors. Present to user: "N assets: <list>. Edit all?"
2. **Wait for explicit confirmation.**
3. Use one `op_id` for the whole ripple (e.g. `add_<Fn>_across_<Iface>`); do not open an undo batch -- every step stays its own undo entry (see conventions/safety.md, Undoability).
4. Interface: `BlueprintEditorLibrary.add_function_graph(iface, "<Fn>")` +
   compile.
5. Each implementor, with per-asset checkpoint:
   `add_event_node(bp, "<Fn>", ...)` (finds interface functions) -> wire the
   implementation -> `compile_bp` must be "OK" -> report `[i/N]` -> assert-stop
   on first failure.
6. Report how many undo entries the ripple produced, so the user knows how far Ctrl+Z reaches.
7. Read-back: overview shows the function on the interface; dump_graph shows
   wired events on every implementor. Save only after the user approves.

## Pitfalls hit

- Compile the interface BEFORE touching implementors, or their event nodes
  reference a stale interface class.
- assert-stop mid-batch still leaves a valid undo unit (end the batch in a
  finally block -- ALWAYS pair begin/end even on failure).
- **The editor stacks its own transactions on the undo pile**: merely OPENING
  an interface asset can auto-add a stub function ("Add New Function") on top
  of the agent's batch, so the user's first Ctrl+Z may consume that instead.
  When guiding a revert, point the user at the batch LABEL in Undo History
  rather than counting keystrokes.

## Acceptance

All assets compile OK; read-back matches; one Ctrl+Z reverts everything.
