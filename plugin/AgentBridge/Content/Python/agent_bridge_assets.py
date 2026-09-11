"""
Asset-editing helpers bundled with the AgentBridge plugin.
Because this lives in the plugin's Content/Python, enabling the plugin puts it
on the editor's Python path: `import agent_bridge_assets as aba`.

Three families:
  MATERIALS  -- author/edit material graphs (parameters, connections, outputs)
  TEXTURES   -- batch-adjust texture settings with dry-run + read-back
  MESHES     -- static mesh settings incl. rebuild-triggering ones (Nanite, LODs)

All write operations are wrapped in ScopedEditorTransaction (Ctrl+Z-able).
Reading an EXISTING material's full graph: use
unreal.AgentBridgeBPLibrary.dump_material_graph (C++ door -- sees orphans too).

Saving (D2, 2026-09-10): saving is the user's action, except for assets the
agent created. Every save in this module goes through save_new(asset), which
saves only when the asset's package file does not yet exist on disk, or when
save_new itself wrote it earlier in this editor session, and refuses
otherwise (SaveRefused). The helpers that edit existing assets
(textures, meshes, tables) therefore leave them modified in memory and say so
in their report or output: the user saves them (Save All).
"""
import os

import unreal

MEL = unreal.MaterialEditingLibrary


# ============================ SAVING ============================

class SaveRefused(RuntimeError):
    """save_new refused: the asset already exists on disk, or cannot be checked."""


# Package names save_new itself wrote in this editor session (the module persists
# across scripts, D1). An asset the agent created is saved more than once in a
# normal run (create_material saves, finalize saves again; a new table is filled
# after its creation), so its own earlier save must not count as "exists on disk".
_SAVED_BY_AGENT = set()


def _package_name(asset):
    """'/Game/Materials/M_Glow' for a loaded asset."""
    try:
        return str(asset.get_outermost().get_name())
    except Exception:
        return str(asset.get_path_name()).split(".", 1)[0]


def package_file(asset):
    """The .uasset (.umap for a World) the asset would be saved to, or None
    when its package is not under /Game/: plugin and engine mount points are
    not mapped to disk here, so save_new never saves them."""
    pkg = _package_name(asset)
    if not pkg.startswith("/Game/"):
        return None
    # Absolute: the engine reports the Content folder relative to its own base directory when the
    # project was launched with a short path, and a relative path is only right while the process
    # CWD is that base directory. An agent script that changed the CWD would otherwise make
    # os.path.exists say False for an existing file and the guard below would let a save through.
    content = str(unreal.Paths.convert_relative_path_to_full(str(unreal.SystemLibrary.get_project_content_directory())))
    ext = ".umap" if isinstance(asset, unreal.World) else ".uasset"
    return os.path.normpath(os.path.join(content, pkg[len("/Game/"):] + ext))


def save_new(asset):
    """Save an asset the agent created. It saves only when the asset's file
    does not exist yet on disk, or when save_new itself wrote it earlier in
    this editor session (so a new material is saved by create_material and
    again by finalize, or after further edits in the same run). Otherwise it
    refuses (SaveRefused): saving existing assets is the user's action (the
    destructive boundary, skills/conventions/safety.md). Returns True after
    a successful save."""
    path = package_file(asset)
    pkg = _package_name(asset)
    if path is None:
        raise SaveRefused(f"refusing to save {pkg}: only /Game/ assets can be checked on disk; "
                          "saving it is the user's action")
    if os.path.exists(path) and pkg not in _SAVED_BY_AGENT:
        raise SaveRefused(f"refusing to overwrite an asset that already exists on disk: {path}; "
                          "saving existing assets is the user's action")
    if not unreal.EditorAssetLibrary.save_loaded_asset(asset, False):
        raise RuntimeError(f"the editor could not save {pkg} (save_loaded_asset returned False)")
    _SAVED_BY_AGENT.add(pkg)
    return True


def _save_or_note(asset):
    """save_new for helpers that edit assets which may already exist: returns
    '' after a save, else the refusal text, so a batch completes and its
    report tells the user what is left for them to save."""
    try:
        save_new(asset)
        return ""
    except SaveRefused as e:
        return f"NOT SAVED (modified in memory, save it yourself): {e}"

# ============================ MATERIALS ============================

def create_material(folder, name):
    """New UMaterial asset. Returns the material object."""
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    mat = tools.create_asset(name, folder, unreal.Material, unreal.MaterialFactoryNew())
    save_new(mat)
    return mat


def add_expression(material, expression_class_name, x=0, y=0):
    """
    Add any expression node by class name, e.g. "MaterialExpressionMultiply",
    "MaterialExpressionTextureSample". (All names are in the Layer 1 catalog:
    grep all.jsonl for MaterialExpression.) Returns the expression object.
    """
    cls = getattr(unreal, expression_class_name)
    return MEL.create_material_expression(material, cls, x, y)


def add_scalar_param(material, param_name, default=0.0, x=0, y=0):
    e = MEL.create_material_expression(material, unreal.MaterialExpressionScalarParameter, x, y)
    e.set_editor_property("parameter_name", param_name)
    e.set_editor_property("default_value", default)
    return e


def add_vector_param(material, param_name, default=(1.0, 1.0, 1.0, 1.0), x=0, y=0):
    e = MEL.create_material_expression(material, unreal.MaterialExpressionVectorParameter, x, y)
    e.set_editor_property("parameter_name", param_name)
    e.set_editor_property("default_value", unreal.LinearColor(*default))
    return e


def add_texture_param(material, param_name, texture=None, x=0, y=0):
    e = MEL.create_material_expression(material,
        unreal.MaterialExpressionTextureSampleParameter2D, x, y)
    e.set_editor_property("parameter_name", param_name)
    if texture:
        e.set_editor_property("texture", texture)
    return e


def connect(from_expr, from_output, to_expr, to_input):
    """Wire two expressions. Output/input names: '' works for single-pin nodes;
    real names via MEL.get_material_expression_input_names(expr)."""
    return MEL.connect_material_expressions(from_expr, from_output, to_expr, to_input)


# Material output properties the agent will most often target
OUTPUTS = {
    "base_color": unreal.MaterialProperty.MP_BASE_COLOR,
    "emissive":   unreal.MaterialProperty.MP_EMISSIVE_COLOR,
    "metallic":   unreal.MaterialProperty.MP_METALLIC,
    "roughness":  unreal.MaterialProperty.MP_ROUGHNESS,
    "specular":   unreal.MaterialProperty.MP_SPECULAR,
    "opacity":    unreal.MaterialProperty.MP_OPACITY,
    "normal":     unreal.MaterialProperty.MP_NORMAL,
}

def connect_output(expr, output_name, material_property):
    """material_property: a key of OUTPUTS ('emissive') or a MaterialProperty enum."""
    prop = OUTPUTS.get(material_property, material_property)
    return MEL.connect_material_property(expr, output_name, prop)


def finalize(material, save=True):
    """Layout nodes, recompile, and save when the material is new. Call once
    after building/editing a graph. The save goes through save_new: a material
    that already exists on disk raises SaveRefused after the recompile; for an
    existing material call finalize(m, save=False) and tell the user to save
    it (Ctrl+S in the material editor, or Save All). Returns True when saved,
    False when not."""
    MEL.layout_material_expressions(material)
    MEL.recompile_material(material)
    if not save:
        return False
    return save_new(material)


# ============================ TEXTURES ============================

def set_texture_settings(asset_paths, dry_run=True, **settings):
    """
    Batch-apply texture settings, e.g.:
        set_texture_settings(paths, dry_run=False,
                             srgb=False, lod_bias=1,
                             compression_settings=unreal.TextureCompressionSettings.TC_MASKS,
                             max_texture_size=1024,
                             lod_group=unreal.TextureGroup.TEXTUREGROUP_WORLD)
    dry_run=True only REPORTS current values -- follow the safety convention:
    show the report, get confirmation, then run with dry_run=False.
    Returns a list of report lines.
    """
    report = []
    to_apply = []
    for p in asset_paths:
        tex = unreal.EditorAssetLibrary.load_asset(p)
        if not tex:
            report.append(f"MISSING: {p}")
            continue
        current = {k: tex.get_editor_property(k) for k in settings}
        report.append(f"{p}: " + ", ".join(f"{k}={current[k]}" for k in settings))
        to_apply.append(tex)

    if not dry_run:
        with unreal.ScopedEditorTransaction("Agent: texture settings"):
            for tex in to_apply:
                for k, v in settings.items():
                    tex.set_editor_property(k, v)
        report.extend(n for n in (_save_or_note(tex) for tex in to_apply) if n)
        report.append(f"APPLIED {settings} to {len(to_apply)} textures")
    return report


# ============================ STATIC MESHES ============================

def _mesh_subsystem():
    return unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)


def set_lightmap_resolution(mesh_path, resolution):
    mesh = unreal.EditorAssetLibrary.load_asset(mesh_path)
    with unreal.ScopedEditorTransaction("Agent: lightmap resolution"):
        mesh.set_editor_property("light_map_resolution", int(resolution))
    note = _save_or_note(mesh)
    if note:
        print(note)
    return mesh.get_editor_property("light_map_resolution")


def set_nanite(mesh_path, enabled, fallback_percent_triangles=None):
    """
    Toggle Nanite. apply_changes=True TRIGGERS A MESH REBUILD -- can take time
    on heavy meshes; warn the user before batch-running this.
    """
    mesh = unreal.EditorAssetLibrary.load_asset(mesh_path)
    sub = _mesh_subsystem()
    ns = sub.get_nanite_settings(mesh)
    ns.enabled = bool(enabled)
    if fallback_percent_triangles is not None:
        ns.fallback_percent_triangles = fallback_percent_triangles
    sub.set_nanite_settings(mesh, ns, apply_changes=True)  # rebuild happens here
    note = _save_or_note(mesh)
    if note:
        print(note)
    return sub.get_nanite_settings(mesh).enabled


def mesh_summary(mesh_path):
    """Read-back card for verification."""
    mesh = unreal.EditorAssetLibrary.load_asset(mesh_path)
    sub = _mesh_subsystem()
    return {
        "lods": sub.get_lod_count(mesh),
        "nanite": sub.get_nanite_settings(mesh).enabled,
        "lightmap_res": mesh.get_editor_property("light_map_resolution"),
        "materials": [str(m.material_interface.get_name()) if m.material_interface else "None"
                      for m in mesh.get_editor_property("static_materials")],
    }


# ============================ GENERIC BATCH (any asset type) ============================

def batch_set_asset_properties(asset_paths, dry_run=True, **props):
    """
    The generalized form of set_texture_settings: works on ANY asset type whose
    knobs are reflected properties (sounds, post-process, skeletal meshes...).
    dry_run=True reports current values only; apply after user confirmation.
    """
    report, to_apply = [], []
    for p in asset_paths:
        a = unreal.EditorAssetLibrary.load_asset(p)
        if not a:
            report.append(f"MISSING: {p}")
            continue
        current = {}
        for k in props:
            try:
                current[k] = a.get_editor_property(k)
            except Exception:
                current[k] = "<no such property>"
        report.append(f"{p}: " + ", ".join(f"{k}={current[k]}" for k in props))
        to_apply.append(a)
    if not dry_run:
        with unreal.ScopedEditorTransaction("Agent: batch asset properties"):
            for a in to_apply:
                for k, v in props.items():
                    a.set_editor_property(k, v)
        report.extend(n for n in (_save_or_note(a) for a in to_apply) if n)
        report.append(f"APPLIED to {len(to_apply)} assets")
    return report


# ============================ SEQUENCER ============================

def create_level_sequence(folder, name, fps=30, length_seconds=5.0):
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    seq = tools.create_asset(name, folder, unreal.LevelSequence,
                             unreal.LevelSequenceFactoryNew())
    seq.set_display_rate(unreal.FrameRate(fps, 1))
    end = int(fps * length_seconds)
    seq.set_playback_start(0)
    seq.set_playback_end(end)
    save_new(seq)
    return seq


def bind_actor(sequence, actor):
    """Possess a level actor in the sequence. Returns the binding proxy."""
    return sequence.add_possessable(actor)


def add_transform_track(binding, fps=30, length_seconds=5.0):
    """Transform track + one section covering the playback range. Returns section."""
    track = binding.add_track(unreal.MovieScene3DTransformTrack)
    section = track.add_section()
    section.set_range(0, int(fps * length_seconds))
    return section


def add_keys(section, channel_index, keys, fps=30):
    """
    Add keys to one channel of a section.
    channel_index for transform sections: 0-2 loc XYZ, 3-5 rot, 6-8 scale.
    keys: list of (time_seconds, value).
    """
    ch = section.get_all_channels()[channel_index]
    for t, v in keys:
        ch.add_key(unreal.FrameNumber(int(t * fps)), v)


def open_in_sequencer(sequence):
    unreal.LevelSequenceEditorBlueprintLibrary.open_level_sequence(sequence)


# ============================ MEDIA ============================

def create_media_pipeline(folder, base_name, file_path=""):
    """
    The standard trio: MediaPlayer + FileMediaSource + MediaTexture, wired
    together. Returns dict of the three assets. Pair the texture with a
    material (author_material recipe) to show video on a surface.
    """
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    player = tools.create_asset(f"MP_{base_name}", folder, unreal.MediaPlayer,
                                unreal.MediaPlayerFactoryNew())
    source = tools.create_asset(f"MS_{base_name}", folder, unreal.FileMediaSource,
                                unreal.FileMediaSourceFactoryNew())
    texture = tools.create_asset(f"MT_{base_name}", folder, unreal.MediaTexture,
                                 unreal.MediaTextureFactoryNew())
    if file_path:
        source.set_editor_property("file_path", file_path)
    texture.set_editor_property("media_player", player)
    for a in (player, source, texture):
        save_new(a)
    return {"player": player, "source": source, "texture": texture}


# ============================ DATA TABLES ============================

def create_data_table(folder, name, row_struct):
    """row_struct: a ScriptStruct (e.g. loaded user struct asset, or
    unreal.load_object(None, '/Game/Data/S_MyRow.S_MyRow'))."""
    factory = unreal.DataTableFactory()
    factory.set_editor_property("struct", row_struct)
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    dt = tools.create_asset(name, folder, unreal.DataTable, factory)
    save_new(dt)
    return dt


def fill_table_from_csv(table, csv_string):
    """Fills the table; saves it only when the table is new (an existing table
    stays modified in memory and the note is printed for the user)."""
    ok = unreal.DataTableFunctionLibrary.fill_data_table_from_csv_string(table, csv_string)
    if ok:
        note = _save_or_note(table)
        if note:
            print(note)
    return ok


def table_to_csv(table):
    return unreal.DataTableFunctionLibrary.export_data_table_to_csv_string(table)


def table_row_names(table):
    return [str(n) for n in unreal.DataTableFunctionLibrary.get_data_table_row_names(table)]


# ============================ CURVES ============================

def create_float_curve(folder, name, keys):
    """
    keys: list of (time, value). Key WRITING uses the C++ door
    (set_float_curve_keys) because the engine doesn't expose it to Python.
    """
    factory = unreal.CurveFactory() if hasattr(unreal, "CurveFactory") else None
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    curve = tools.create_asset(name, folder, unreal.CurveFloat,
                               unreal.CurveFloatFactory())
    path = curve.get_path_name()
    times = [float(t) for t, _ in keys]
    values = [float(v) for _, v in keys]
    ok = unreal.AgentBridgeBPLibrary.set_float_curve_keys(path, times, values)
    save_new(curve)
    return curve if ok else None
