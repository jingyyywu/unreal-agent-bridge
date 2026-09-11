# Recipe: build_level_sequence

**Intent**: create a Level Sequence, bind level actors, add tracks and keys --
camera moves, prop animation, simple cinematics.
**Applies when**: any UE project; keyframed animation over time.
**Executor**: python (`agent_bridge_assets` sequencer family).
**Status**: verified (combined test pass, 2026-07-14).

## Key calls

```python
import agent_bridge_assets as aba
seq = aba.create_level_sequence("/Game/Cinematics", "SEQ_Intro", fps=30, length_seconds=5)
binding = aba.bind_actor(seq, some_level_actor)      # possessable
section = aba.add_transform_track(binding, 30, 5.0)
aba.add_keys(section, channel_index=2, keys=[(0, 100.0), (2.5, 400.0), (5, 100.0)])  # loc Z
aba.open_in_sequencer(seq)                           # let the user see it
```

## Domain knowledge

- Transform section channels: 0-2 location XYZ, 3-5 rotation, 6-8 scale.
- Time is in FRAMES internally; helpers convert seconds via fps -- keep one
  fps value per sequence and pass it consistently.
- Possessables reference LEVEL actors (binding breaks if the actor is deleted
  or the wrong level is open); spawnables (add_spawnable_from_instance) travel
  with the sequence -- ask which the user wants for portable cinematics.
- Other common tracks: MovieSceneVisibilityTrack, MovieSceneFloatTrack (for
  scalar properties), MovieSceneCameraCutTrack (needs a CineCamera bound).

## Acceptance

Sequence opens in Sequencer with visible tracks/keys; scrubbing moves the
actor; playback range matches the requested length.
