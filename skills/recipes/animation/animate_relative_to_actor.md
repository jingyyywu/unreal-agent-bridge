# Recipe: animate_relative_to_actor

**Intent**: make a mesh/actor continuously **rotate / translate / scale** at
speed x relative to some actor (or one of its own components). "Sphere orbiting
a light", "platform bobbing up and down", "sign pulsing its scale" are all
instances -- this is a **motion-pattern family** recipe, more general than
"orbit".
**Applies when**: any UE project; simple continuous motion (complex paths /
physics are out of scope).
**Executor**: bp_graph.
**Status**: graph patterns designed; per-pin steps to be filled in after the
first live run (known debt from incubator promotion).

## Parameter schema

| Param | Type | Default | Notes |
|---|---|---|---|
| motion | enum | orbit | orbit / spin / bob (oscillating translation) / pulse (oscillating scale) |
| rate | float | 1.0 | speed (turns/s or units/s), instance editable = True |
| target | actor ref | self | what to move relative to (required for orbit), instance editable = True |
| amplitude | float | 100 | amplitude for bob/pulse; radius for orbit |

## Graph patterns (shared skeleton: Tick-driven, time-parameterized)

All motions share: `Event Tick -> compute -> Set(Actor)Transform-family call`

- **spin** (simplest): Tick -> `AddActorLocalRotation(DeltaRotation = rate * DeltaSeconds)`
  <- use Tick's DeltaSeconds pin, not GetTimeSeconds
- **bob**: Tick -> `SetActorRelativeLocation(base + sin(t*rate) * amplitude * axis)`
- **pulse**: same as bob but into `SetActorScale3D`
- **orbit**: t*rate as angle theta -> target position + (cos theta, sin theta) * amplitude ->
  `SetActorLocation`. `target` is an instance-editable Actor variable, position
  read via `GetActorLocation`.

## Pitfalls (predicted; update after first live run)

- Orbit's `target` is an object-reference variable: use
  `add_variable(bp, "Target", "actor", "", True)` (supported since the
  actor-ref type extension).
- Decomposition principle showcase: for "3 Hz blinking light + sphere orbiting
  it", this recipe only handles the orbit; the blink belongs to
  make_blinking_light. Both recipes act on the same BP.

## Acceptance

Compiles OK; rate/target adjustable in Details; motion is smooth in PIE and
reacts immediately to rate changes.
