# Conventions: Blueprint Idioms (quality beyond "it compiles")

Working is not well-built. These are UE community idioms the agent follows by
default; deviate only with a stated reason.

## Event-driven beats polling

- **Proximity detection**: a SphereCollision component +
  OnComponentBeginOverlap/EndOverlap events. Per-Tick distance polling is a
  workaround, not an idiom -- in DEVELOPMENT mode, report the missing
  bridge capability instead of silently choosing it (SKILL.md 0.5), and
  never harvest a polling-based recipe.
- **Delays / cooldowns / periodic checks**: prefer timers
  (SetTimerByFunctionName) or Delay nodes over accumulating time on Tick.
- **Reacting to state changes**: prefer event dispatchers / interface events
  over checking a flag every frame.
- **Target acquisition**: maintain the answer incrementally via overlap
  events (a cached CurrentTarget, set on BeginOverlap / cleared on
  EndOverlap) so the action key does O(1) work -- never query-and-iterate at
  press time when events can keep the answer current. For look-driven games
  the standard is a camera trace ("focus") instead. (Origin: 2026-07-13,
  the author challenged a per-press GetOverlappingActors+ForEach plan.)

## Interface design (what belongs in a BPI)

- A Blueprint Interface is the **contract between an instigator and its
  targets** -- it carries the commands external callers send (`OnInteract`).
  Internal sensing and presentation (how an actor detects the player, how it
  advertises availability) are each blueprint's private business and must NOT
  appear in the interface.
- Litmus test for every proposed interface function: **"who calls this?"**
  If the honest answer is "the actor itself", it does not belong in the
  interface -- use a plain variable set or an internal custom event.
  Messaging yourself through your own interface is always a design smell.
- When the user says "use a BPI", that means: place the interface at the
  instigator-target boundary. It does NOT mean routing every wire through it.
  (Origin: 2026-07-13 -- EnterRange/ExitRange wrongly placed in the interface
  and self-messaged; the contract should have been a single OnInteract.)

## Input architecture (non-negotiable)

- **All player input belongs to the possessed Pawn or the PlayerController.**
  World objects (interactables, props, triggers) NEVER own key/axis events --
  they expose an interface (or events) and get COMMANDED by the input owner.
- Reasons this is a hard rule, not taste: input key nodes default to
  **Consume Input = true**, so two actors listening for the same key means
  only one ever hears it (observed live: "T only worked on the sphere",
  2026-07-13); input-enabled world actors also break the moment there are
  N > 1 of them or input contexts change.
- If the project has no custom Pawn/GameMode yet, building them IS part of
  the correct solution -- say so and build them; do not scatter EnableInput
  over world actors as a shortcut.

## What legitimately belongs on Tick

Genuinely continuous, every-frame work: procedural motion (the bob/spin
patterns), camera smoothing, values derived from time. Gate it: disable Tick
or early-out with a Branch when the actor is idle if the actor count can
grow.

## Origin

2026-07-13, the author's review of the interaction demo: "everything ended up
on Event Tick -- sometimes there are better ways. Should this come from
skills or from agent intelligence?" Answer: from skills. Model capability
varies; conventions do not.
