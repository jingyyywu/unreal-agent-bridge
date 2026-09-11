# Recipe: fixup_redirectors

**Intent**: find and resolve ObjectRedirectors left behind by asset moves/
renames -- rewrite referencing packages to the new path, then delete the
redirector. The programmatic "Fix Up Redirectors".
**Applies when**: after any organize_assets pass on a project where moved
assets were referenced; general project hygiene.
**Executor**: bridge C++ door (FixupReferencers is NOT exposed to Python).
**Born from**: 2026-07-13, verified: 1 referenced mesh moved -> redirector ->
fixed, map reference rewritten to the new path.
**Status**: verified (promoted 2026-07-13)

## Steps

```python
lib = unreal.AgentBridgeBPLibrary
ar = unreal.AssetRegistryHelpers.get_asset_registry()

def redirectors(root="/Game"):
    return [str(a.package_name) for a in ar.get_assets_by_path(root, recursive=True)
            if str(a.asset_class_path.asset_name) == "ObjectRedirector"]

print("before:", redirectors())            # report to user
n = lib.fixup_redirectors("/Game")          # returns count fixed
unreal.EditorLoadingAndSavingUtils.save_dirty_packages(True, True)
print("fixed:", n, "| after:", redirectors())
```

## Pitfalls hit

- **A modal "Redirector Update Report" dialog pops at the end**, waiting for
  the user to click "Delete Unreferenced Redirectors" / "Keep Redirectors".
  This BLOCKS the call and will time out the MCP channel (>35 s).
  Consequences (see also conventions/safety.md "Modal-dialog operations"):
  1. **Run fixup as the LAST step of a job, never mid-task** -- a user who
     has looked away during a long run will miss the dialog and the session
     stalls on timeout.
  2. **Secure the user's attention FIRST**: "I'm about to fix redirectors,
     a dialog will pop on your side -- please watch for it" + which button
     to click (Delete = remove the now-empty redirector; the normal choice
     for a solo local project). Get an acknowledgment before calling.
  3. The fixup itself completes regardless of the timeout -- re-query
     redirectors to confirm rather than trusting the (possibly timed-out)
     return value.
  4. Always run it in its OWN exec call so a timeout doesn't take other
     steps down with it.
- Redirectors exist only for assets that were referenced when moved
  (see organize_assets); an unreferenced move leaves nothing to fix.
- Verify success by re-reading a referencer's dependencies: it should now
  point at the NEW path.

## Acceptance

Redirector count drops to zero; referencing assets' dependencies point to the
new paths; referenced content (placed actors etc.) still resolves.
