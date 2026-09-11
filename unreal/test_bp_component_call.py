"""
Bridge verification: component-level calls + set_pin_default + actor-ref variable.
Run: python bridge\\client.py exec-file unreal\\test_bp_component_call.py

Builds a "breathing light" (smooth sine-driven intensity, not on/off):
  Event Tick -> LightComponent.SetIntensity(
      MapRangeClamped( sin(GetTimeSeconds * PulseSpeed), -1, 1, 0, 5000 ) )
Component access pattern: an inherited native component ("PointLightComponent")
is fetched with a variable-get node, whose output wires into the function
node's hidden "self" pin.
"""
import unreal

lib = unreal.AgentBridgeBPLibrary

bp = lib.create_blueprint_asset("/Game/Generated", "BP_BreathingLight", "PointLight")
print(f"created: {bp or 'FAILED'}")
print("var PulseSpeed:", lib.add_variable(bp, "PulseSpeed", "float", "2.0", True))
# actor-ref type support check (not used in the graph, just proves the type parses)
print("var DebugTarget (actor ref):", lib.add_variable(bp, "DebugTarget", "actor", "", True))

ev    = lib.add_event_node(bp, "ReceiveTick", 0, 0)
time  = lib.add_call_function_node(bp, "GameplayStatics", "GetTimeSeconds", 0, 250)
speed = lib.add_variable_node(bp, "PulseSpeed", False, 0, 400)
mul   = lib.add_call_function_node(bp, "KismetMathLibrary", "Multiply_DoubleDouble", 250, 300)
sin   = lib.add_call_function_node(bp, "KismetMathLibrary", "Sin", 450, 300)
remap = lib.add_call_function_node(bp, "KismetMathLibrary", "MapRangeClamped", 650, 300)
comp  = lib.add_variable_node(bp, "PointLightComponent", False, 650, 100)  # inherited native component
setin = lib.add_call_function_node(bp, "LightComponent", "SetIntensity", 950, 0)

nodes = {"ev": ev, "time": time, "speed": speed, "mul": mul,
         "sin": sin, "remap": remap, "comp": comp, "setin": setin}
for k, v in nodes.items():
    print(f"node {k}: {v or 'FAILED'}")

# Eyes first: print pins so failures below are debuggable
for k in ("remap", "comp", "setin"):
    print(f"--- pins of {k} ---")
    for p in lib.list_node_pins(bp, nodes[k]):
        print("   ", p)

# Literal defaults on remap's unconnected range pins
for pin, val in [("InRangeA", "-1.0"), ("InRangeB", "1.0"),
                 ("OutRangeA", "0.0"), ("OutRangeB", "5000.0")]:
    print(f"set {pin}={val}:", lib.set_pin_default(bp, remap, pin, val))

wires = [
    ("exec tick->setin",     ev,    "then",                setin, "execute"),
    ("time->mul.A",          time,  "ReturnValue",         mul,   "A"),
    ("speed->mul.B",         speed, "PulseSpeed",          mul,   "B"),
    ("mul->sin.A",           mul,   "ReturnValue",         sin,   "A"),
    ("sin->remap.Value",     sin,   "ReturnValue",         remap, "Value"),
    ("remap->setin.NewIntensity", remap, "ReturnValue",    setin, "NewIntensity"),
    ("comp->setin.self",     comp,  "PointLightComponent", setin, "self"),  # component-level call!
]
for label, src, sp, dst, dp in wires:
    print(f"connect {label}: {lib.connect_pins(bp, src, sp, dst, dp)}")

print("compile:", lib.compile_bp(bp))

bp_class = unreal.EditorAssetLibrary.load_blueprint_class(bp)
sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
actor = sub.spawn_actor_from_class(bp_class, unreal.Vector(300, 0, 300))
print(f"spawned: {actor.get_actor_label() if actor else 'FAILED'}  -> press Play to see it breathe")
