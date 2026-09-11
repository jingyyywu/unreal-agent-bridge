# Recipe: phased_sine_component_motion

**Intent**: drive N components of one Blueprint with the same periodic motion,
each offset in phase (wave rings, chase lights, kinetic-sculpture loops).
**Applies when**: any UE project; N similar components already exist on the BP
(see recipes/assets/add_components_to_blueprint.md); simple periodic motion.
**Executor**: bp_graph (artist-tunable output; pairs with instance-editable
knob variables).
**Born from**: 2026-07-12, same composite task as add_components_to_blueprint.
Promoted same day.
**Verified**: UE 5.7.4 -- 6 components, 52 nodes, 72 wires, compiled and ran
on first attempt (BP_CubeCircleWave).

## Parameter schema

| Param | Type | Default | Instance editable? | Notes |
|---|---|---|---|---|
| n | int | 6 | no (structural) | component count |
| phase_step | float | 2*pi/n | no (baked as pin defaults) | phase offset between neighbors |
| knobs | floats | -- | **yes** | e.g. DistanceFromOrigin, Amplitude -- whatever the user should tune |

## Graph pattern

Shared nodes (create ONCE): Event Tick, GetTimeSeconds, one variable-get per
knob. **One variable-get node fans out to any number of wires** -- do not
create per-component duplicates of knob getters.

Per component i (generate in a Python loop over the bridge calls):
```
phase_i = i * phase_step                     # baked via set_pin_default
pos: cos(phase_i)*Radius, sin(phase_i)*Radius   # constants * knob (Multiply, B=const)
osc: sin(GetTimeSeconds + phase_i) * Amplitude  # Add(B=phase_i) -> Sin -> Multiply
MakeVector(X, Y, Z) -> K2_SetRelativeLocation(self = component getter)
```

Exec wiring: chain the setters -- Tick.then -> Set1.execute, Set1.then ->
Set2.execute, ... (one Tick, N sequential writes; fine for small N).

## Pitfalls

- Per-component constants (cos/sin/phase) go in as **pin defaults**
  (`set_pin_default`), not extra nodes -- halves the node count.
- `K2_SetRelativeLocation` is the C++ UFunction name for the "Set Relative
  Location" node (the catalog lists the Python alias `set_relative_location`;
  AddCallFunctionNode needs the C++ name).
- Generate the graph with a Python loop over bridge calls; hand-placing rows
  (y0 = i * 500) keeps the layout readable.

## Acceptance

Compiles OK; in PIE the components move as one traveling wave; knob edits in
the Details panel take effect live.
