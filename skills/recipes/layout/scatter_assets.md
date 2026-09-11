# Recipe: scatter_assets

**Intent**: randomly scatter N instances of one (or several) assets in a region,
with random rotation/scale, optionally snapped to the ground.
**Applies when**: any UE project; level dressing, quick scene population.
**Executor**: python (one-off editor operation, no BP needed).

## Parameter schema

| Param | Type | Default | Notes |
|---|---|---|---|
| asset_paths | list[str] | required | e.g. ["/Game/Meshes/SM_Rock_01", ...]; picked at random if several |
| count | int | 5 | |
| center / radius | vector / float | origin / 500 | scatter disc (or use a box) |
| random_yaw | bool | True | use rotation_range for full random rotation |
| scale_range | (min,max) | (1,1) | uniform scale jitter |
| align_to_surface | bool | False | downward line trace to snap to ground |

## Steps

```python
import unreal, random, math
sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
with unreal.ScopedEditorTransaction("Agent: scatter"):   # undoable, see safety.md
    for i in range(count):
        asset = unreal.EditorAssetLibrary.load_asset(random.choice(asset_paths))
        a = random.uniform(0, 2*math.pi); r = radius * math.sqrt(random.random())
        loc = center + unreal.Vector(math.cos(a)*r, math.sin(a)*r, 0)
        rot = unreal.Rotator(0, 0, random.uniform(0,360))   # Rotator(pitch,roll,yaw) -- order trap!
        actor = sub.spawn_actor_from_object(asset, loc, rot)
        s = random.uniform(*scale_range); actor.set_actor_scale3d(unreal.Vector(s,s,s))
```

Ground snap: after spawning, `LineTraceSingle` downward from loc+(0,0,10000);
use the hit point as the final location (signature in the catalog,
SystemLibrary.json).

## Pitfalls

- `unreal.Rotator(a,b,c)` argument order is **pitch, roll, yaw** -- to randomize
  facing, change the third one.
- Uniform distribution in a disc needs `sqrt(random())`; plain random() clusters
  toward the center.
- `spawn_actor_from_object` takes an asset object, not a path -- load_asset first.

## Acceptance

Correct count; even distribution without clustering; transforms feel random;
one Ctrl+Z undoes everything.
