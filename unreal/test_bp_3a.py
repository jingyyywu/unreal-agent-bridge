"""
Phase 3A acceptance: an external command creates a Blueprint asset with a
variable, and it compiles.
Run: python bridge\\client.py exec-file unreal\\test_bp_3a.py
"""
import unreal

lib = unreal.AgentBridgeBPLibrary  # our C++ library, auto-exposed by reflection

# 1. Create a BP (parent: Actor) under /Game/Generated
bp_path = lib.create_blueprint_asset("/Game/Generated", "BP_AgentTest", "Actor")
print(f"created: {bp_path or 'FAILED'}")

# 2. Add a float variable
ok = lib.add_variable(bp_path, "BlinkFrequency", "float", "2.0", False)
print(f"add_variable BlinkFrequency(float=2.0): {ok}")

# 3. Compile
print(f"compile: {lib.compile_bp(bp_path)}")
