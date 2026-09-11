# Recipe: create_blueprint_interface

**Intent**: create a Blueprint Interface asset with named functions.
**Applies when**: any UE project; setting up decoupled communication between BPs.
**Executor**: python (factories + BlueprintEditorLibrary are fully exposed).
**Born from**: 2026-07-13, interface coordinated-edit experiment.
**Status**: verified (promoted 2026-07-13)

## Steps

```python
tools = unreal.AssetToolsHelpers.get_asset_tools()
iface = tools.create_asset("BPI_Name", "/Game/Path", unreal.Blueprint,
                           unreal.BlueprintInterfaceFactory())
bel = unreal.BlueprintEditorLibrary
g = bel.add_function_graph(iface, "FunctionName")   # one per function
bel.compile_blueprint(iface)
```

## Pitfalls hit

- The factory may create a stub graph ("NewFunction_0") -- rename it via
  `bel.find_graph` + `bel.rename_graph` instead of adding a duplicate.
- Functions added this way have no parameters (v1 boundary); parameter
  authoring on interface functions is unexplored.
- Implementing the interface on a BP needs the C++ door
  `AgentBridgeBPLibrary.implement_interface`; the interface's functions then
  become addable events via `add_event_node` (searches implemented interfaces).

## Acceptance

get_blueprint_overview on an implementor lists the interface; add_event_node
finds the interface function by name; everything compiles.
