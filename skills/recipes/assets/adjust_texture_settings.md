# Recipe: adjust_texture_settings

**Intent**: batch-adjust texture import/runtime settings (compression, sRGB,
LOD bias/group, max size, mip generation) with dry-run and read-back.
**Applies when**: any UE project; texture hygiene passes, platform budgets,
fixing mis-imported masks/normals.
**Executor**: python (`agent_bridge_assets.set_texture_settings`).
**Status**: verified (combined test pass, 2026-07-14).

## Flow (the dry-run IS the protocol)

```python
import agent_bridge_assets as aba
paths = unreal.EditorAssetLibrary.list_assets("/Game/Textures", recursive=True)
# 1. report current values -> show the user, ask for confirmation
print(aba.set_texture_settings(paths, dry_run=True, srgb=None ...))
# 2. after explicit confirmation:
aba.set_texture_settings(paths, dry_run=False,
                         compression_settings=unreal.TextureCompressionSettings.TC_MASKS,
                         srgb=False)
```

## Domain knowledge baked in

- Masks/data textures: TC_MASKS + srgb=False (a common import mistake).
- Normal maps: TC_NORMALMAP (import usually sets it; verify, don't assume).
- `max_texture_size` caps without reimport; `lod_bias` trades quality for
  memory globally; `lod_group` should match usage (UI textures ->
  TEXTUREGROUP_UI etc.).
- Changing compression triggers a re-encode on save -- large batches take
  time; warn the user.

## Acceptance

Dry-run report matches expectation; post-apply read-back shows new values;
spot-check one texture in the editor.
