# Recipe: make_blinking_light

**Intent**: a light that blinks at a controllable frequency, tunable
per-instance in the level.
**Applies when**: any UE project; trigger words like "blinking / flashing /
strobing light".
**Executor**: bp_graph (the output is a BP that artists open and maintain).
**Verified**: 2026-07-12, UE 5.7.4, first attempt.

## Parameter schema

| Param | Type | Default | Notes |
|---|---|---|---|
| frequency | float | 6.0 | radian frequency; 6 about one blink per second visually |
| light_class | string | PointLight | also SpotLight / RectLight |
| asset_name | string | BP_BlinkingLight | |
| folder | string | /Game/Generated | |

## Graph design (avoids Timeline -- curve assets can't be scripted)

```
Event Tick -> SetActorHiddenInGame( sin(GetTimeSeconds * BlinkFrequency) > 0 )
```

## Steps (all via unreal.AgentBridgeBPLibrary)

1. `create_blueprint_asset(folder, asset_name, light_class)`
2. `add_variable(bp, "BlinkFrequency", "float", str(frequency), True)`
   <- instance editable **must be True** (a user knob; see conventions/variables.md)
3. Place nodes: `add_event_node(bp,"ReceiveTick",0,0)`; `add_call_function_node` x4:
   GameplayStatics.GetTimeSeconds / KismetMathLibrary.Multiply_DoubleDouble /
   KismetMathLibrary.Sin / Actor.SetActorHiddenInGame;
   `add_variable_node(bp,"BlinkFrequency",False,...)`
4. Wire (exec: Tick.then -> SetHidden.execute; data chain: time -> mul.A,
   freq -> mul.B, mul -> sin.A, sin -> gr.A, gr -> SetHidden.bNewHidden,
   where gr = Greater_DoubleDouble)
5. `compile_bp(bp)` must return OK -> spawn into the level -> ask the user to
   verify in PIE

## Pitfalls

- Ghost Tick node: `add_event_node` already handles reuse; never create a
  second Tick manually.
- `GetTimeSeconds` returns float, math nodes take double: the schema converts
  automatically, verified reliable.
- For a smooth "breathing" fade instead of hard on/off: remap sin into an
  intensity and call LightComponent.SetIntensity with the component getter
  pattern -- see recipe notes in `unreal/test_bp_component_call.py`.

## Acceptance

Compiles OK; BlinkFrequency visible and instance-editable on the BP; the light
blinks at the expected rate in PIE.

## Reference implementation

`unreal/test_bp_3b_blinking_light.py` (runs end-to-end)
