# Recipe: organize_assets

**Intent**: inventory a content folder, propose a reorganization (naming
convention + type-based folders), and execute approved moves/renames.
**Applies when**: any UE project; cleanup passes, onboarding messy projects,
enforcing team conventions.
**Executor**: python (EditorAssetLibrary + AssetRegistry).
**Born from**: 2026-07-13, verified on 6 deliberately messy assets.
**Status**: verified (promoted 2026-07-13)

## Parameter schema

| Param | Type | Default | Notes |
|---|---|---|---|
| root | string | /Game | folder to organize |
| convention | dict | UE community (SM_/M_/BP_/T_ + type folders) | prefix + folder per asset class |
| exclusions | list | maps, config-referenced assets | see pitfalls |

## Steps

1. **Inventory** (read-only): `AssetRegistry.get_assets_by_path(root, recursive=True)`
   -> group by folder, report name/class per asset to the user.
2. **Propose**: build a move list (old path -> new path with prefix), present
   it inside a self-contained confirmation question (safety.md step 3).
3. **Execute** after approval:
   `EditorAssetLibrary.rename_asset(src, dst)` per move (rename = move),
   inside a ScopedEditorTransaction; save dirty packages.
4. **Read back**: re-inventory, confirm structure; delete now-empty folders
   (`does_directory_have_assets` -> `delete_directory`).

## Pitfalls hit

- **Do NOT move maps**: project settings (GameDefaultMap etc.) reference them
  by path in config files, which redirectors do NOT cover.
- **Redirectors only appear when a moved asset is REFERENCED by something
  else** -- unreferenced assets rename cleanly with no redirector left.
  Consequently: after organizing a real (referenced) project, expect
  redirectors and run the fixup_redirectors recipe afterward.
- rename_asset returns False if the target package already exists -- check
  before proposing collisions.
- Empty source folders linger after moves; clean them explicitly.

## Acceptance

Re-inventory matches the approved plan; nothing outside the approved list
moved; empty folders gone; user confirmed in Content Browser.
