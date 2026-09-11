"""Tests for agent_loop/tools.py catalog_lookup. They read the project's catalog,
so either the editor is open on the bridge (the catalog is located through
it) or AGENTBRIDGE_CATALOG points at a scanned catalog folder:
    set AGENTBRIDGE_CATALOG=<Project>\Saved\AgentBridge\catalog
    python agent_loop/test_tools.py
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tools  # noqa: E402


class CatalogLookupTests(unittest.TestCase):
    def test_overview_is_names_and_properties(self):
        out = tools.catalog_lookup("PointLightComponent")
        self.assertIn("(parent: LocalLightComponent)", out)
        self.assertIn("properties:", out)
        self.assertIn("intensity (float) ro", out)
        self.assertIn("methods:", out)
        self.assertIn("set_attenuation_radius", out)
        self.assertNotIn("def ", out, "the overview must not contain full signatures")
        self.assertLess(len(out), 12000)

    def test_actor_overview_shows_tags_property(self):
        out = tools.catalog_lookup("Actor")
        self.assertIn("tags (Array[Name]) rw", out)

    def test_filter_returns_typed_signatures(self):
        out = tools.catalog_lookup("PointLightComponent", "intensity")
        self.assertIn("def set_intensity(self, new_intensity: float) -> None", out)
        self.assertIn("property intensity (float) ro", out)
        self.assertNotIn("set_attenuation_radius", out)

    def test_filter_no_match_points_back(self):
        out = tools.catalog_lookup("PointLightComponent", "zzzzz")
        self.assertIn("no method or property name contains", out)
        self.assertFalse(out.startswith("not found"), "the class exists; the loop must still register the lookup")

    def test_unknown_class(self):
        self.assertTrue(tools.catalog_lookup("NoSuchClassXYZ").startswith("not found in catalog"))

    def test_struct_lookup(self):
        out = tools.catalog_lookup("Rotator")
        self.assertIn("Rotator", out)
        self.assertIn("pitch (double) rw, roll (double) rw, yaw (double) rw", out, "struct properties are listed")
        self.assertIn("def to_vector(self) -> Vector", out, "a small struct gets full signatures")

    def test_schema_has_filter(self):
        lookup = next(t for t in tools.TOOLS if t["function"]["name"] == "catalog_lookup")
        self.assertIn("filter", lookup["function"]["parameters"]["properties"])
        self.assertEqual(lookup["function"]["parameters"]["required"], ["class_name"])


    def test_small_class_overview_has_full_signatures(self):
        out = tools.catalog_lookup("AgentBridgeBPLibrary")
        self.assertIn("Full signatures below", out)
        self.assertIn("def create_blueprint_asset(cls, folder_path: str, asset_name: str, parent_class_name: str) -> str", out)
        self.assertIn("def implement_interface(cls, blueprint_path: str, interface_path: str) -> bool", out)

    def test_kismet_prefix_hint(self):
        out = tools.catalog_lookup("KismetSystemLibrary")
        self.assertTrue(out.startswith("not found in catalog"))
        self.assertIn("use 'SystemLibrary'", out)

    def test_read_recipe(self):
        self.assertIn("BlueprintInterfaceFactory", tools.read_recipe("create_blueprint_interface"))
        self.assertIn("| Recipe |", tools.read_recipe("INDEX"))
        self.assertTrue(tools.read_recipe("../../agent_loop/config").startswith("no recipe named"))
        self.assertTrue(tools.read_recipe("").startswith("recipe name required"))

    def test_set_plan_and_step_in_schema_and_registry(self):
        names = [t["function"]["name"] for t in tools.TOOLS]
        self.assertIn("set_plan", names)
        plan = next(t for t in tools.TOOLS if t["function"]["name"] == "set_plan")
        self.assertEqual(plan["function"]["parameters"]["required"], ["title", "steps"])
        exec_tool = next(t for t in tools.TOOLS if t["function"]["name"] == "unreal_exec")
        self.assertIn("step", exec_tool["function"]["parameters"]["properties"])
        self.assertNotIn("step", exec_tool["function"]["parameters"]["required"], "step is optional: the executor attributes a script without it to the step in progress")
        self.assertIs(tools._REGISTRY["set_plan"], tools.set_plan)
        self.assertEqual(tools.set_plan("x", [{"label": "a", "op": "todo"}]), "no run is open")

    def test_read_recipe_in_schema_and_registry(self):
        names = [t["function"]["name"] for t in tools.TOOLS]
        self.assertEqual(names, ["unreal_exec", "finish", "ask_user", "set_plan", "catalog_lookup", "catalog_search", "read_recipe"])
        self.assertIn("read_recipe", tools._REGISTRY)
        self.assertIn("| Recipe |", tools.dispatch("read_recipe", {"name": "INDEX"}))


if __name__ == "__main__":
    unittest.main()
