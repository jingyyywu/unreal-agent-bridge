# Recipe Index

| Recipe | Domain | Intent in one line | Executor | Status |
|---|---|---|---|---|
| [make_blinking_light](lighting/make_blinking_light.md) | lighting | light blinking at a tunable frequency | bp_graph | verified |
| [animate_relative_to_actor](animation/animate_relative_to_actor.md) | animation | mesh rotates/translates/scales relative to an actor (orbit/spin/bob/pulse) | bp_graph | designed, untested |
| [scatter_assets](layout/scatter_assets.md) | layout | randomly scatter N assets in a region | python | designed, untested |
| [batch_edit_properties](assets/batch_edit_properties.md) | assets | batch read/edit properties by filter | python | designed, untested |
| [add_components_to_blueprint](assets/add_components_to_blueprint.md) | assets | add N named components to a BP asset with template defaults | python | verified |
| [phased_sine_component_motion](animation/phased_sine_component_motion.md) | animation | N components, same periodic motion, phase-offset (wave/chase) | bp_graph | verified |
| [analyze_impact](assets/analyze_impact.md) | assets | recursive blast-radius report (referencers/dependencies) -- mandatory step 1 of complex edits | python | verified |
| [create_blueprint_interface](bp_authoring/create_blueprint_interface.md) | bp_authoring | create a BP Interface asset with named functions | python | verified |
| [extend_interface_across_implementors](bp_authoring/extend_interface_across_implementors.md) | bp_authoring | add a function to an interface + implement across all implementors (ripple edit, protocol-instantiated) | mixed | verified |
| [organize_assets](assets/organize_assets.md) | assets | inventory -> propose -> approved moves/renames -> read-back (naming + folder conventions) | python | verified |
| [author_material](materials/author_material.md) | materials | create/edit material graphs (params, wiring, outputs) via bundled helpers | python | verified |
| [adjust_texture_settings](assets/adjust_texture_settings.md) | assets | batch texture settings with dry-run + read-back | python | verified |
| [adjust_static_mesh_settings](assets/adjust_static_mesh_settings.md) | assets | lightmap/Nanite/LOD settings incl. rebuild-triggering ops | python | verified |
| [build_level_sequence](sequencer/build_level_sequence.md) | sequencer | create sequence, bind actors, tracks + keys | python | verified |
| [setup_media_playback](media/setup_media_playback.md) | media | MediaPlayer/Source/Texture trio + screen material | python | verified |
| [manage_data_tables](assets/manage_data_tables.md) | assets | DataTable creation + CSV/JSON round-trip | python | verified |
| [fixup_redirectors](assets/fixup_redirectors.md) | assets | find & resolve ObjectRedirectors left by moves/renames | bridge C++ | verified |

## Asset-type coverage map (updated 2026-07-14)

| Asset family | Status | Path |
|---|---|---|
| Blueprints (author + edit + read) | done, C++ doors (26 fns) | AgentBridgeBPLibrary |
| Materials (author + read) | done, python module + DumpMaterialGraph door | agent_bridge_assets |
| Textures / any property-based asset | done, generic batch (dry-run built in) | batch_set_asset_properties |
| Static meshes (settings, Nanite, LODs) | done, python module | agent_bridge_assets |
| Level actors (spawn/edit/query) | done, native python | EditorActorSubsystem |
| Sequencer | done, python module | agent_bridge_assets |
| Media (player/source/texture) | done, python module | agent_bridge_assets |
| DataTables | done, python module | agent_bridge_assets |
| Float curves (keys) | done, C++ door pair | Set/GetFloatCurveKeys |
| Skeletal meshes (settings) | done, via subsystem + generic batch | SkeletalMeshEditorSubsystem |
| Sounds (properties) | done, generic batch | batch_set_asset_properties |
| Niagara (user params, placement) | partial, params only -- GRAPH authoring not exposed, C++ big-ticket | roadmap |
| AnimBP (state machines, anim graphs) | not exposed, C++ big-ticket (TornLux AnimLibrary precedent) | roadmap |
| Landscape / Foliage painting | not exposed, tooling-heavy, not scriptable cleanly | roadmap |
| UMG widget authoring | not exposed, unexplored | roadmap |

## Bridge capabilities & known limits (check here when a recipe gets stuck)

- Component-bound events: IMPLEMENTED (`add_component_bound_event`, e.g.
  OnComponentBeginOverlap) and battle-tested in the interaction demo rework.
- `add_variable` full type grammar (since 2026-07-14 rebuild): basics
  (bool/byte/int/int64/float/name/string/text), structs (vector/vector2d/
  rotator/transform/linearcolor/color + struct:<Name>), references (actor/
  object:<Class>/class:<Class>/softobject:<Class>/softclass:<Class>),
  enum:<Name>, containers (array:<T>/set:<T>/map:<K>,<V>). Container defaults
  unsupported -- pass "". (BP_GlowCube/Sphere LitColor predates this and uses
  the vector-RGB workaround; can be migrated to linearcolor on request.)
- **Component-level calls**: fetch an inherited native component with
  `add_variable_node(bp, "PointLightComponent", False, ...)` and wire its output
  into the function node's `self` pin. Pattern demonstrated in
  `unreal/test_bp_component_call.py`.
- `set_pin_default` sets literal defaults on unconnected input pins.
- Timeline nodes are intentionally unsupported (curve assets can't be scripted)
  -- continuous motion always uses the Tick pattern.

## Incubator -> promotion flow

Drafts in `_incubator/` are reviewed by the maintainer: general-purpose ->
moved into a domain folder + registered in this index; project-specific ->
moved to `_local/`; low quality -> deleted.
