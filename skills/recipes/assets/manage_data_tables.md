# Recipe: manage_data_tables

**Intent**: create DataTables from a row struct and round-trip their contents
as CSV/JSON -- bulk data editing in the agent's native medium (text).
**Applies when**: any UE project; config-driven gameplay data, bulk edits,
imports from spreadsheets.
**Executor**: python (`agent_bridge_assets` + DataTableFunctionLibrary).
**Status**: verified (combined test pass, 2026-07-14).

## Key calls

```python
import agent_bridge_assets as aba
row_struct = unreal.load_object(None, "/Game/Data/S_ItemRow.S_ItemRow")
dt = aba.create_data_table("/Game/Data", "DT_Items", row_struct)
aba.fill_table_from_csv(dt, csv_text)      # text in -> table
print(aba.table_to_csv(dt))                # table -> text (edit -> refill)
print(aba.table_row_names(dt))
```

## Domain knowledge

- The CSV's first column is the row NAME; remaining headers must match the
  struct's property names (exported CSV shows the exact expected format --
  export first, edit, refill).
- fill_* REPLACES the whole table. For partial edits: export, modify the
  text, refill -- and dry-run by showing the user the diff first
  (safety.md applies: this is a destructive replace).
- Row structs made in the editor (UserDefinedStruct) have mangled internal
  property names in CSV (e.g. "Health_2_ABC123..."); export-first reveals
  them. Native C++ structs export clean names.

## Acceptance

Row names read back correctly; exported CSV matches expectations; spot-check
values in the table editor.
