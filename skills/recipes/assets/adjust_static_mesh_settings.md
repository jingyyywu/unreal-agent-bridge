# Recipe: adjust_static_mesh_settings

**Intent**: change static mesh asset settings -- lightmap resolution, Nanite
enable/disable, LOD build settings -- including the ones that trigger a mesh
rebuild.
**Applies when**: any UE project; lighting prep, Nanite migration passes,
LOD budget tuning.
**Executor**: python (`agent_bridge_assets` module + StaticMeshEditorSubsystem).
**Status**: verified (combined test pass, 2026-07-14).

## Key calls

```python
import agent_bridge_assets as aba
aba.set_lightmap_resolution("/Game/Meshes/SM_Cube", 128)
aba.set_nanite("/Game/Meshes/SM_Cube", True)   # REBUILDS the mesh
print(aba.mesh_summary("/Game/Meshes/SM_Cube"))  # read-back card
```

## Rebuild-triggering operations (handle with care)

- `set_nanite(..., apply_changes=True)` and `set_lod_build_settings` rebuild
  the mesh: seconds on primitives, minutes on heavy assets. For batches:
  dry-run list first, confirm, report progress per mesh (complex-edit
  protocol applies at >2 assets).
- A rebuild dirties the asset AND can dirty dependent levels; save both.

## Domain knowledge baked in

- Lightmap resolution is per-ASSET here; per-INSTANCE overrides exist on the
  component (`overridden_light_map_res`) -- ask which the user means.
- Nanite: meshes with vertex animation/WPO or translucency need review before
  enabling; fallback_percent_triangles controls the non-Nanite fallback.

## Acceptance

`mesh_summary` read-back matches; for Nanite, the mesh shows the Nanite badge
in the Content Browser tooltip / renders with Nanite visualization.
