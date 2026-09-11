# Conventions: Validation Loop

**A BP graph that compiles is not a BP graph that is correct.** After every
authoring/modification pass, in order:

1. **Before wiring**: unsure about a pin name? `list_node_pins(bp, node_guid)`
   for the real names -- pin names are case-sensitive and some pins are hidden;
   a wrong guess doesn't error, it just returns False.
2. **Check every connection's return value**: a False from `connect_pins` means
   stop and investigate immediately; don't keep stacking.
3. **Compile**: `compile_bp(bp)` must return "OK". For "OK (warnings)", read the
   warnings.
4. **Read-back verification**: read key properties of the generated asset back
   via Python to confirm they actually landed (variable exists, default correct,
   node count right).
5. **Runtime verification**: for anything with runtime behavior (Tick/events),
   ask the user to eyeball it in PIE and tell them exactly what they should see
   ("the light should blink ~3 times per second").

## Script hygiene for improvised (Layer 3) code

- **Wrap every improvised script in try/except printing
  `traceback.format_exc()`** -- uncaught exceptions can come back as a silent
  `success: false` with EMPTY output, costing blind retries. An explicit
  except block always gets you the real error. (Cost us three round-trips,
  2026-07-13.)
- **Pin-name casing**: `connect_pins` matches case-insensitively (FName
  semantics), so "Then" works for the real pin "then" -- but `dump_graph`
  reports REAL names, and Python string comparison is case-sensitive. When
  parsing dumps, always compare with `.lower()`.

## Known type gotchas

- A BP "float" is really `PC_Real/double`; older APIs like `GetTimeSeconds`
  return single-precision floats. The schema's `TryCreateConnection` inserts
  conversion nodes automatically -- verified reliable.
- Use `add_event_node` for events: it reuses the pre-placed ghost nodes
  (Tick/BeginPlay). Never create a second node for the same event.
