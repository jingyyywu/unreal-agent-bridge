# Recipe: batch_edit_properties

**Intent**: select a batch of actors (or assets) by condition; read/modify a
property in bulk. "Multiply intensity of every point light on this floor by
0.8", "hide everything named *_old", "list all meshes without Nanite".
**Applies when**: any UE project. Bulk chores are where an agent's value
density peaks.
**Executor**: python.

## Parameter schema

| Param | Type | Notes |
|---|---|---|
| filter | dict | class / name substring / tag / folder, combinable |
| property_path | string | e.g. "intensity" (component properties need the component first) |
| operation | enum | set / multiply / add / read_only (report only) |
| value | any | |

## Steps (the safety rails ARE this recipe's soul; see safety.md)

```python
import unreal
sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
# 1. Filter
targets = [a for a in sub.get_all_level_actors()
           if isinstance(a, unreal.PointLight) and "Hall" in a.get_actor_label()]
# 2. Dry-run: report first, wait for user confirmation
print(f"will affect {len(targets)}:", [a.get_actor_label() for a in targets[:5]], "...")
# -- only after the user confirms --
# 3. Transaction-wrapped batch write
with unreal.ScopedEditorTransaction("Agent: batch edit"):
    for a in targets:
        comp = a.point_light_component            # field name from catalog, PointLight.json
        comp.set_intensity(comp.intensity * 0.8)  # prefer setters over raw assignment
```

## Pitfalls

- Most properties live on a **component**, not the actor (a light's intensity is
  on point_light_component). The actor's catalog JSON lists component field names.
- If a `set_xxx()` setter exists, use it -- setters trigger render-state updates;
  raw property assignment sometimes doesn't refresh visuals.
- Never try to write properties marked [Read-Only] in the catalog.
- For assets (not actors): same pattern with
  `EditorAssetLibrary.list_assets` + `get_asset`.

## Acceptance

Dry-run count matches user expectation; spot-check 2-3 objects by reading values
back; a single Ctrl+Z rolls back everything.
