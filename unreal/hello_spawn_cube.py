"""
Hello world: spawn a cube in the current level with Python.
Run inside Unreal: Tools > Execute Python Script and pick this file,
or from outside: python bridge\\client.py exec-file unreal\\hello_spawn_cube.py

Verifies: the Python Editor Script Plugin works and can modify the scene.
"""
import unreal

# EditorActorSubsystem is the recommended UE5 entry point for editor actor ops
# (the old unreal.EditorLevelLibrary is deprecated)
actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)

# Engine-bundled basic cube mesh, present in every project
cube_mesh = unreal.EditorAssetLibrary.load_asset("/Engine/BasicShapes/Cube")

location = unreal.Vector(0, 0, 100)  # 1 m above origin (Unreal units are cm)
rotation = unreal.Rotator(0, 0, 0)

actor = actor_sub.spawn_actor_from_object(cube_mesh, location, rotation)
actor.set_actor_label("Hello_Cube_From_Python")

unreal.log(f"Spawned: {actor.get_actor_label()} at {actor.get_actor_location()}")
