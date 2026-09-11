# Recipe: add_components_to_blueprint

**Intent**: add N components (e.g. StaticMeshComponent) to a Blueprint asset,
named, with per-component template defaults (mesh, relative transform).
**Applies when**: any UE project; any task whose BP needs owned components
("a BP with six cubes", "a BP with a light and a collision box").
**Executor**: python (pure editor operation on the asset; no graph work) --
this capability is NOT in AgentBridgeBPLibrary; it rides on an engine
subsystem that IS exposed to Python.
**Born from**: 2026-07-12, "BP with 6 cubes in a circle, sine-wave bobbing,
phase-offset by 1/6 period" (composite task, decomposed). Promoted same day.
**Verified**: UE 5.7.4, 6 components, first attempt.

## Parameter schema

| Param | Type | Default | Instance editable? | Notes |
|---|---|---|---|---|
| bp_path | string | required | n/a | object path of an existing Blueprint |
| component_class | class | StaticMeshComponent | n/a | any component class |
| names | list[str] | required | n/a | one per component, become BP variable names |
| defaults | dict per component | {} | n/a | editor properties for the template (static_mesh, relative_location, relative_scale3d...) |

## Steps

```python
sds = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
bp = unreal.load_asset(bp_path)
root = sds.k2_gather_subobject_data_for_blueprint(bp)[0]
for name, props in zip(names, defaults):
    params = unreal.AddNewSubobjectParams(parent_handle=root,
                                          new_class=component_class,
                                          blueprint_context=bp)
    handle, fail = sds.add_new_subobject(params)       # check fail == ''
    sds.rename_subobject(handle, name)
    data = sds.k2_find_subobject_data_from_handle(handle)
    comp = unreal.SubobjectDataBlueprintFunctionLibrary.get_object(data)
    for k, v in props.items():
        comp.set_editor_property(k, v)
unreal.AgentBridgeBPLibrary.compile_bp(bp_path)         # REQUIRED before graph work
```

## Pitfalls

- `get_object` fires a DeprecationWarning ("Use GetAssociatedObject") -- still
  works on 5.7; migrate when it breaks.
- Template objects are named `<Name>_GEN_VARIABLE` -- normal, not an error.
- **CDO read-back is a trap**: component pointers on the CDO are None (SCS
  components exist only on spawned instances). Verify by spawning an instance
  and calling `get_components_by_class`, not by poking the CDO.
- Compile after adding components, or the generated-class properties don't
  exist yet and `add_variable_node(bp, "Cube1", ...)` fails.
- After compile, components are addressable in the graph as inherited
  variables (variable-get node -> function node's `self` pin).

## Acceptance

Spawned instance reports the expected component count/names/meshes via
`get_components_by_class`; BP compiles OK.

## Possible improvement

Consider porting into AgentBridgeBPLibrary as a C++ UFUNCTION
(add_component_to_blueprint) so it appears in the catalog with a typed
signature -- currently it's Python-pattern knowledge only.
