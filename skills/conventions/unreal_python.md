# Conventions: Unreal Python pitfalls

Six traps in the editor's Python API that cost a capable model a run each
(the scene-building session of 2026-09-10; the Rotator one had already been
caught by the eval on 2026-09-08). None of them is a bridge bug: the call
succeeds and the result is wrong, or the call fails with an error that
points elsewhere. Read them once; the examples are the rule.

## 1. `unreal.Rotator(a, b, c)` is (roll, pitch, yaw), not (pitch, yaw, roll)

The positional order is the C++ constructor's, and it is not the order the
editor's Details panel shows. A camera "pitched down 30 degrees" written as
`Rotator(-30, 0, 0)` rolls it instead; the scene looked empty and black
because the viewport camera pointed away and the DirectionalLight pointed
up. Always use the keyword form.

    rot = unreal.Rotator(roll=0.0, pitch=-30.0, yaw=45.0)      # never Rotator(-30, 45, 0)

## 1b. `unreal.Color(a, b, c)` is (B, G, R), not (R, G, B)

`FColor`'s positional order is the memory layout of the struct, blue first.
`unreal.Color(255, 110, 30)` meant as a warm orange gives a blue light; the
only place it shows is the viewport (a screenshot caught it on 2026-09-11,
counts and read-backs could not). Use the keyword form, or `LinearColor`
where the API takes one.

    c = unreal.Color(r=255, g=110, b=30, a=255)      # never Color(255, 110, 30)

## 2. `SubobjectDataSubsystem` is an engine subsystem

`unreal.get_editor_subsystem(unreal.SubobjectDataSubsystem)` raises; the
subsystem lives on the engine, not the editor. The recipe
`recipes/assets/add_components_to_blueprint.md` already does it right: read
the recipe before writing the call.

    sds = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)     # not get_editor_subsystem

## 3. `unreal.Array` (and every engine container) is not JSON-serializable

`json.dumps` fails on the lists the engine returns (`unreal.Array`,
`unreal.Map`, `unreal.Set`) and on engine structs. Convert to plain Python
first; for structs, pick the fields you need.

    print(json.dumps([str(a.get_actor_label()) for a in list(actors)]))   # list(...) first, str(...) on names

## 4. HISM: clear, set the mesh and add instances in ONE script added nothing

`clear_instances()`, `set_editor_property("static_mesh", mesh)` and
`add_instances(transforms, False)` in the same script left the component
with 0 instances; the same calls in two scripts worked. Split the mesh
assignment from the instance batch into two scripts, and read back
`get_instance_count()` after `add_instances` so a silent zero is seen at
once.

    # script A: hism.set_editor_property("static_mesh", mesh)
    # script B: n = hism.add_instances(transforms, False); assert hism.get_instance_count() == len(transforms)

## 5. `inspect.signature` fails on `AgentBridgeBPLibrary` functions

Our doors are builtins to Python: `inspect.signature` raises
`ValueError: no signature found`. The signature is the first line of
`__doc__` (also in the catalog's `typed` field and in
`unreal_find_function`).

    print(unreal.AgentBridgeBPLibrary.add_variable.__doc__.splitlines()[0])    # not inspect.signature(...)
