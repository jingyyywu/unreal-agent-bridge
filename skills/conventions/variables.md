# Conventions: BP Variables

## Instance Editable (per-variable decision, never a blanket default)

- **Set true**: knobs the user tweaks per-instance in the level -- frequency,
  speed, color, intensity, radius, count.
- **Keep false**: internal state, runtime caches, intermediate logic values.
  Enabling everything floods the Details panel with meaningless entries and
  hurts the user.
- Rule of thumb: **"after placing this actor, will the artist want to twist
  this knob?"** Yes -> true.
- Origin: 2026-07-12, the author's correction -- the first version defaulted
  everything to true and was rejected.

## Naming

- Variables: PascalCase, self-describing: `BlinkFrequency`, not `freq` / `f1`.
- BP assets: `BP_` prefix + description: `BP_BlinkingLight`.
- Generated assets go to `/Game/Generated/` unless the user specifies a path.

## Defaults

- Give numeric parameters a default that produces a visible effect the moment
  the actor lands in the scene (frequency 6, not 0 -- a 0 default makes users
  think the thing is broken).
