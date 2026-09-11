# Recipe: author_material

**Intent**: create or edit a material graph -- parameterized, agent-built
shader graphs (glow, masks, simple surfaces).
**Applies when**: any UE project; material work that fits expression graphs.
**Executor**: python (`agent_bridge_assets` module, bundled with the plugin).
**Status**: verified (combined test pass, 2026-07-14); saving rule updated
2026-09-10 (D2), not yet re-verified live.

## Key calls

```python
import agent_bridge_assets as aba
m = aba.create_material("/Game/Materials", "M_Glow")
color = aba.add_vector_param(m, "GlowColor", (1, 1, 1, 1))
power = aba.add_scalar_param(m, "GlowStrength", 1.0)
mul   = aba.add_expression(m, "MaterialExpressionMultiply")
aba.connect(color, "", mul, "A")
aba.connect(power, "", mul, "B")
aba.connect_output(mul, "", "emissive")
aba.finalize(m)   # layout + recompile + save (new materials only), ALWAYS last
```

## Saving: new materials only (decision 2026-09-10, D2)

Saving is the user's action, except for assets the agent created. `finalize`
saves through `aba.save_new(m)`, which saves only when the file does not
exist yet, or when `save_new` itself wrote it earlier in this editor session,
and raises `SaveRefused` otherwise; the same rule covers `create_material` and
every other save in the module.

- A material created in this run: `aba.finalize(m)` saves it (again, after
  the save inside `create_material`; iterate and call it once more, still
  fine). Done.
- An EXISTING material (it has a file on disk): `aba.finalize(m, save=False)`
  does the layout and the recompile only, then tell the user, as one
  executable sentence, to save it: "press Ctrl+S in the material editor for
  /Game/Materials/M_Glow" or "Save All". Do not call `save_asset` /
  `save_loaded_asset` yourself: the executor refuses such scripts.
- If `finalize(m)` raised `SaveRefused`, the recompile already happened;
  nothing is lost, the material is simply unsaved: tell the user to save.

## Reading an existing material first (mandatory before edits)

`unreal.AgentBridgeBPLibrary.dump_material_graph(path)` -- full JSON of every
expression (orphans included), parameters, and output bindings. The
Python-only alternative (walking back from outputs) misses orphan nodes.

## Pitfalls (predicted; confirm at validation)

- Expression class names come from the catalog (grep MaterialExpression in
  all.jsonl); input/output pin names via
  `MEL.get_material_expression_input_names(expr)` -- '' addresses single-pin
  nodes.
- `finalize()` is not optional: without the recompile the material renders
  stale or black. Without the save (an existing material) it renders right
  but is lost when the editor closes: hence the sentence to the user.
- Editing a material used in the level triggers shader recompiles -- batch
  edits, then finalize once.
- Parameters (not constants) whenever the user might tweak: instances and
  runtime both depend on them.
- Procedural noise from WorldPosition in a Custom node shimmers under TSR/TAA
  below one cell per pixel; sample a small nearest-filtered noise texture with
  WorldPosition.xy / 100 instead (2026-09-10).

## Acceptance

dump_material_graph shows the intended structure; the material renders in the
viewport; parameters visible in a created material instance; a new material
has its `.uasset` on disk, an existing one was named to the user for saving.
