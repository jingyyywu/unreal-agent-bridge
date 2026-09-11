"""
Layer 1 full scanner (plugin-bundled copy) -- sweeps the entire `unreal` module
into a typed JSON capability catalog.

Because this file lives in the plugin's Content/Python folder, enabling the
plugin puts it on the editor's Python path automatically. Run it from the
editor's Python console (Output Log -> switch Cmd to Python):

    import agent_bridge_scan; agent_bridge_scan.run()

Output goes to <YourProject>/Saved/AgentBridge/catalog/ .
Optional but recommended first: Project Settings -> Python -> enable
"Developer Mode (all users)" and restart, so the scanner can harvest fully
typed signatures from the generated PythonStub.

Re-run after engine upgrades or when this plugin adds new functions.
"""
import unreal
import json
import os
import re
import time
import inspect
import warnings

# Big projects emit dozens of engine DeprecationWarnings (renamed enums etc.)
# while we getattr our way through the module -- pure noise for a scan.
warnings.simplefilter("ignore", DeprecationWarning)


def _first_line(s):
    return s.strip().splitlines()[0].strip() if s else ""


def _load_stub_signatures():
    stub_path = os.path.join(unreal.Paths.project_intermediate_dir(), "PythonStub", "unreal.py")
    if not os.path.exists(stub_path):
        unreal.log_warning(f"PythonStub not found ({stub_path}). Enable Project Settings > "
                           "Python > Developer Mode and restart to get parameter types.")
        return {}
    sigs = {}
    cls_re = re.compile(r"^class (\w+)\(")
    def_re = re.compile(r"^    def (\w+)\(")
    current_cls, pending_name, pending_lines = None, None, []
    with open(stub_path, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = cls_re.match(line)
            if m:
                current_cls, pending_name = m.group(1), None
                continue
            if pending_name is not None:
                pending_lines.append(line.rstrip())
                if line.rstrip().endswith(":"):
                    sigs[(current_cls, pending_name)] = " ".join(
                        x.strip() for x in pending_lines)[:-1].strip()
                    pending_name = None
                continue
            m = def_re.match(line)
            if m and current_cls:
                name, text = m.group(1), line.rstrip()
                if text.endswith(":"):
                    sigs[(current_cls, name)] = text.strip()[:-1].strip()
                else:
                    pending_name, pending_lines = name, [text]
    unreal.log(f"stub type library loaded: {len(sigs)} typed signatures")
    return sigs


def _scan_class(cls, stub_sigs):
    entry = {"class": cls.__name__,
             "parent": cls.__mro__[1].__name__ if len(cls.__mro__) > 1 else None,
             "doc": _first_line(cls.__doc__), "methods": [], "properties": []}
    for name in sorted(dir(cls)):
        if name.startswith("_"):
            continue
        try:
            attr = getattr(cls, name)
        except Exception:
            continue
        doc = getattr(attr, "__doc__", "") or ""
        kind = type(attr).__name__
        if callable(attr):
            m = {"name": name, "signature": _first_line(doc)}
            typed = None
            for base in cls.__mro__:
                typed = stub_sigs.get((base.__name__, name))
                if typed:
                    break
            if typed:
                m["typed"] = typed
            if kind in ("builtin_function_or_method", "staticmethod"):
                m["static"] = True
            entry["methods"].append(m)
        elif kind == "getset_descriptor":
            entry["properties"].append({"name": name, "info": _first_line(doc)})
    return entry


def _scan_enum(cls):
    members = []
    for name in sorted(dir(cls)):
        if name.startswith("_"):
            continue
        try:
            attr = getattr(cls, name)
            if isinstance(attr, cls):
                members.append({"name": name, "value": getattr(attr, "value", None)})
        except Exception:
            continue
    return {"enum": cls.__name__, "doc": _first_line(cls.__doc__), "members": members}


def run(out_root=None):
    t0 = time.time()
    out_root = out_root or os.path.join(unreal.Paths.project_saved_dir(), "AgentBridge", "catalog")
    stub_sigs = _load_stub_signatures()
    names = [n for n in dir(unreal) if not n.startswith("_")]
    unreal.log(f"unreal module exposes {len(names)} top-level names, scanning...")

    index = {"engine": unreal.SystemLibrary.get_engine_version(),
             "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
             "counts": {"class": 0, "struct": 0, "enum": 0, "function": 0, "other": 0, "error": 0},
             "entries": {}}
    module_functions, jsonl_lines = [], []

    for i, name in enumerate(names):
        if i % 2000 == 0 and i > 0:
            unreal.log(f"  ...{i}/{len(names)} ({time.time()-t0:.0f}s)")
        try:
            obj = getattr(unreal, name)
            if inspect.isclass(obj):
                if issubclass(obj, unreal.EnumBase):
                    kind, sub, data = "enum", "enums", _scan_enum(obj)
                    stats = {"members": len(data["members"])}
                elif issubclass(obj, unreal.StructBase):
                    kind, sub, data = "struct", "structs", _scan_class(obj, stub_sigs)
                    stats = {"methods": len(data["methods"]), "properties": len(data["properties"])}
                else:
                    kind, sub, data = "class", "classes", _scan_class(obj, stub_sigs)
                    stats = {"methods": len(data["methods"]), "properties": len(data["properties"])}
                shard = name[0].upper()
                path = os.path.join(out_root, sub, shard)
                os.makedirs(path, exist_ok=True)
                with open(os.path.join(path, f"{name}.json"), "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=1, ensure_ascii=False)
                index["entries"][name] = {"kind": kind, "file": f"{sub}/{shard}/{name}.json", **stats}
                index["counts"][kind] += 1
                jsonl_lines.append(json.dumps({"name": name, "kind": kind,
                                               "parent": data.get("parent"), **stats},
                                              ensure_ascii=False))
            elif callable(obj):
                module_functions.append({"name": name, "doc": _first_line(obj.__doc__)})
                index["counts"]["function"] += 1
            else:
                index["counts"]["other"] += 1
        except Exception as e:
            index["counts"]["error"] += 1
            index["entries"][name] = {"kind": "error", "error": str(e)[:200]}

    os.makedirs(out_root, exist_ok=True)
    with open(os.path.join(out_root, "module_functions.json"), "w", encoding="utf-8") as f:
        json.dump(module_functions, f, indent=1, ensure_ascii=False)
    with open(os.path.join(out_root, "all.jsonl"), "w", encoding="utf-8") as f:
        f.write("\n".join(jsonl_lines))
    with open(os.path.join(out_root, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, indent=1, ensure_ascii=False)

    c = index["counts"]
    unreal.log(f"AgentBridge catalog done ({time.time()-t0:.0f}s): "
               f"{c['class']} classes / {c['struct']} structs / {c['enum']} enums / "
               f"{c['error']} errors -> {out_root}")
    return out_root
