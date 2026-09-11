# Recipe: analyze_impact

**Intent**: given any asset, recursively discover what it references and what
references it (the "blast radius"), and present the result to the user before
any system-level edit. Generic across ALL soft-reference systems: Blueprint
Interfaces, AnimBPs, GameModes, state machines, materials, levels -- to the
AssetRegistry they are all just packages referencing packages.
**Applies when**: any task touching an asset the agent didn't create, or any
system with more than 2 related assets. This recipe is the mandatory Step 1
of the complex-edit protocol (conventions/safety.md).
**Executor**: python (AssetRegistry is fully exposed).
**Born from**: 2026-07-13, the author's requirement: "when working on big systems
the agent must recursively explore what's related, then ask: this is big,
these are the related blueprints, do you want me to edit them all at once?"
**Status**: verified (promoted 2026-07-13)

## Parameter schema

| Param | Type | Default | Notes |
|---|---|---|---|
| package | string | required | e.g. "/Game/Generated/BP_CubeCircleWave" (package path, no .Asset suffix) |
| direction | enum | both | referencers / dependencies / both |
| depth | int | 2 | recursion limit; keep small, webs explode fast |
| include_engine | bool | False | usually noise; enable when debugging engine-asset links |

## Steps

```python
ar = unreal.AssetRegistryHelpers.get_asset_registry()
opts = unreal.AssetRegistryDependencyOptions(include_soft_package_references=True,
                                             include_hard_package_references=True)

def explore(pkg, fn, depth, seen):
    if depth < 0 or pkg in seen: return []
    seen.add(pkg)
    out = []
    for other in (fn(pkg, opts) or []):
        s = str(other)
        if s.startswith("/Script") or (s.startswith("/Engine") and not include_engine):
            continue
        out.append((pkg, s))
        out += explore(s, fn, depth - 1, seen)
    return out

refs = explore(package, ar.get_referencers, depth, set())
deps = explore(package, ar.get_dependencies, depth, set())
# -> format as a tree, show counts + asset classes, PRESENT TO USER, then ask:
#    "this system involves N assets: <list>. Edit all at once / subset / abort?"
```

## Pitfalls hit

- **The registry reads DISK state**: unsaved levels/assets are invisible.
  Save dirty packages (or warn the user) before trusting an empty result.
- An empty referencer list can be TRUE (nothing references it) -- distinguish
  "safe to edit freely" from "didn't look properly".
- Filter `/Script/...` (native classes) always; filter `/Engine/...` by default.
- Depth 2 is usually enough to answer "how big is this"; deeper is for maps.

## Acceptance

For a placed BP: its map shows up as referencer; its meshes/materials show as
dependencies. The user sees a readable summary with counts before any edit.
