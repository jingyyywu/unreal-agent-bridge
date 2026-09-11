"""
Phase 3B end-to-end acceptance: generate a blinking light Blueprint from zero.
Run: python bridge\\client.py exec-file unreal\\test_bp_3b_blinking_light.py

Graph logic (avoids Timeline -- curve assets can't be scripted; uses Tick + sine):
  Event Tick -> SetActorHiddenInGame( sin(GameTime * BlinkFrequency) > 0 )
The light blinks at a rate controlled by BlinkFrequency. Parent class: PointLight.
"""
import unreal

lib = unreal.AgentBridgeBPLibrary

# ---------- 1. Create BP (parent PointLight, has a light built in) + frequency var ----------
bp = lib.create_blueprint_asset("/Game/Generated", "BP_BlinkingLight", "PointLight")
print(f"created: {bp or 'FAILED'}")
# BlinkFrequency is a knob the user tweaks in the level -> instance editable True
print("add BlinkFrequency:", lib.add_variable(bp, "BlinkFrequency", "float", "6.0", True))

# ---------- 2. Place nodes (keep the GUIDs for wiring) ----------
ev   = lib.add_event_node(bp, "ReceiveTick", 0, 0)                                  # Event Tick
time = lib.add_call_function_node(bp, "GameplayStatics", "GetTimeSeconds", 0, 200)  # game time
freq = lib.add_variable_node(bp, "BlinkFrequency", False, 0, 350)                   # read frequency
mul  = lib.add_call_function_node(bp, "KismetMathLibrary", "Multiply_DoubleDouble", 300, 250)
sin  = lib.add_call_function_node(bp, "KismetMathLibrary", "Sin", 500, 250)
gr   = lib.add_call_function_node(bp, "KismetMathLibrary", "Greater_DoubleDouble", 700, 250)
hide = lib.add_call_function_node(bp, "Actor", "SetActorHiddenInGame", 500, 0)

nodes = {"ev": ev, "time": time, "freq": freq, "mul": mul, "sin": sin, "gr": gr, "hide": hide}
for k, v in nodes.items():
    print(f"node {k}: {v or 'FAILED'}")

# Debugging eyes: print every node's pins (check here when a connection fails)
for k, v in nodes.items():
    if v:
        print(f"--- pins of {k} ---")
        for p in lib.list_node_pins(bp, v):
            print("   ", p)

# ---------- 3. Wire ----------
wires = [
    ("exec: tick->hide",         ev,   "then",           hide, "execute"),
    ("data: time->mul.A",        time, "ReturnValue",    mul,  "A"),
    ("data: freq->mul.B",        freq, "BlinkFrequency", mul,  "B"),
    ("data: mul->sin.A",         mul,  "ReturnValue",    sin,  "A"),
    ("data: sin->gr.A",          sin,  "ReturnValue",    gr,   "A"),
    ("data: gr->hide.bNewHidden", gr,  "ReturnValue",    hide, "bNewHidden"),
]
for label, src, sp, dst, dp in wires:
    print(f"connect {label}: {lib.connect_pins(bp, src, sp, dst, dp)}")

# ---------- 4. Compile ----------
print("compile:", lib.compile_bp(bp))

# ---------- 5. Place it in the level; press Play to watch it blink ----------
bp_class = unreal.EditorAssetLibrary.load_blueprint_class(bp)
actor_sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
actor = actor_sub.spawn_actor_from_class(bp_class, unreal.Vector(0, 0, 300))
print(f"spawned in level: {actor.get_actor_label() if actor else 'FAILED'}")
