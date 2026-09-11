"""
retrieval.py -- intent-based search over the L1 catalog.

Today the agent finds functions by class name (index.json) or by grep
(all.jsonl). This module adds a retrieval layer: one record per method,
tokenized for code identifiers, ranked by BM25. Embeddings come later as a
second ranker; the record format is shared.

    python retrieval.py build                 # -> <catalog>/retrieval/records.jsonl
    python retrieval.py build-index [dir]     # records + embeddings, what the Monitor's "Prepare catalog" runs
    python retrieval.py search "set light intensity" [k]

The catalog is the current project's (<Project>/Saved/AgentBridge/catalog,
found through bridge/catalog.py); every function takes an explicit `catalog`
path for tests and tools, and resolves the project's when given None.
"""
import json
import os
import re
import sys
import threading
import time

from rank_bm25 import BM25Okapi

import catalog as _catalog

DEFAULT_CATALOG = None      # None = the running editor's project (bridge/catalog.py); AGENTBRIDGE_CATALOG overrides


def _dir(catalog):
    return catalog or _catalog.ensure()

# ---- tokenization: the part that matters most for code text ----------------

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
_ALNUM = re.compile(r"(?<=[a-zA-Z])(?=[0-9])|(?<=[0-9])(?=[a-zA-Z])")
_NONWORD = re.compile(r"[^a-z0-9]+")
_SUFFIXES = ("ations", "ation", "ings", "ing", "ies", "ers", "er", "ed", "es", "s")


def _stem(tok):
    """Crude suffix stripping so rotate/rotation/rotating share a stem.
    Good enough for identifiers; not a real stemmer."""
    if len(tok) <= 4:
        return tok
    for suf in _SUFFIXES:
        if tok.endswith(suf) and len(tok) - len(suf) >= 3:
            return tok[: -len(suf)]
    return tok


def tokenize(text):
    """'PointLightComponent.set_actor_scale3d(new_scale: Vector)' ->
    ['point','light','component','set','actor','scale','3','d','new','scale','vector']"""
    text = _CAMEL.sub(" ", text)          # split CamelCase
    text = _ALNUM.sub(" ", text)          # split letter|digit boundaries (scale3d -> scale 3 d)
    text = text.replace("_", " ")         # split snake_case
    return [_stem(t) for t in _NONWORD.split(text.lower()) if t]


# ---- records: one per method -------------------------------------------------

# Methods every UObject / struct carries. They say nothing about intent and
# would otherwise flood results whenever a class name matches the query.
BOILERPLATE = {
    "copy", "assign", "export_text", "import_text", "static_struct", "static_class",
    "to_tuple", "cast", "call_method", "get_editor_property", "set_editor_property",
    "set_editor_properties", "get_class", "get_fname", "get_name", "get_outer",
    "get_outermost", "get_path_name", "get_full_name", "get_world", "get_default_object",
    "acquire_editor_element_handle", "modify", "rename", "is_package_external",
    "get_typed_outer", "get_editor_subsystem", "get_engine_subsystem",
}


def build_records(catalog=DEFAULT_CATALOG):
    catalog = _dir(catalog)
    index_path = os.path.join(catalog, "index.json")
    with open(index_path, encoding="utf-8") as f:
        index = json.load(f)

    # Pass 1: load every class file once; remember parent and method signatures.
    classes = {}
    for name, entry in index["entries"].items():
        if entry.get("kind") not in ("class", "struct") or "file" not in entry:
            continue
        with open(os.path.join(catalog, entry["file"]), encoding="utf-8") as f:
            data = json.load(f)
        classes[name] = {
            "parent": data.get("parent"),
            "doc": data.get("doc", ""),
            "methods": {m["name"]: (m.get("typed") or m.get("signature") or "") for m in data.get("methods", [])},
        }

    # Boilerplate = whatever the root types define; every class inherits it.
    # Derived from the catalog, with the hand list only as a fallback.
    boilerplate = set(BOILERPLATE)
    for root in ("Object", "StructBase", "_ObjectBase", "_WrapperBase"):
        if root in classes:
            boilerplate |= set(classes[root]["methods"])

    # Pass 2: one record per method, attached to the class that DEFINES it.
    # A method is inherited (skip) when the parent has the same name + signature.
    records = []
    for name, cls in classes.items():
        parent = classes.get(cls["parent"]) if cls["parent"] else None
        for mname, sig in cls["methods"].items():
            if mname in boilerplate:
                continue
            if parent and parent["methods"].get(mname) == sig:
                continue  # inherited unchanged -> the parent's record covers it
            records.append({
                "id": f"{name}.{mname}",
                "class": name,
                "method": mname,
                "signature": sig,
                "doc": cls["doc"],
                # method name twice: "what it does" outweighs "where it lives"
                "text": f"{name} {mname} {mname} {sig} {cls['doc']}",
            })
    return records


def build(catalog=DEFAULT_CATALOG):
    catalog = _dir(catalog)
    out_dir = os.path.join(catalog, "retrieval")
    os.makedirs(out_dir, exist_ok=True)
    records = build_records(catalog)
    with open(os.path.join(out_dir, "records.jsonl"), "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"{len(records)} method records -> {out_dir}/records.jsonl", file=sys.stderr)
    return records


# ---- BM25 index ----------------------------------------------------------------

class Bm25Index:
    def __init__(self, records):
        self.records = records
        self._bm25 = BM25Okapi([tokenize(r["text"]) for r in records])

    def search(self, query, k=10):
        scores = self._bm25.get_scores(tokenize(query))
        top = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
        return [(self.records[i], float(scores[i])) for i in top if scores[i] > 0]


def load_records(catalog=DEFAULT_CATALOG):
    catalog = _dir(catalog)
    path = os.path.join(catalog, "retrieval", "records.jsonl")
    if not os.path.exists(path):
        return build(catalog)
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f]


_INDEX = None


def search(query, k=10, catalog=DEFAULT_CATALOG):
    """Module-level convenience with a lazily built, cached index."""
    global _INDEX
    if _INDEX is None:
        _INDEX = Bm25Index(load_records(catalog))
    return _INDEX.search(query, k)


def format_hits(hits):
    return "\n".join(f"{r['id']}  |  {r['signature']}" for r, _ in hits) or "no match"


# ---- embedding index (second ranker) ------------------------------------------
# Same records, ranked by semantic similarity instead of word overlap. Uses a
# small pre-trained sentence-embedding model on CPU; nothing is trained here.

EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"   # 384 dims, ~90 MB
# ONNX copy of the same model, shipped inside the plugin (gitignored, packaged with dist).
ONNX_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "plugin", "AgentBridge", "Content", "Python",
    "models", "all-MiniLM-L6-v2")


def fetch_onnx(model_name=EMBED_MODEL, out_dir=ONNX_DIR):
    """One-time download of the ONNX export + tokenizer into the plugin folder."""
    from huggingface_hub import hf_hub_download
    os.makedirs(out_dir, exist_ok=True)
    for fname in ("onnx/model.onnx", "tokenizer.json"):
        path = hf_hub_download(model_name, fname, local_dir=out_dir)
        print("fetched", path)
    return out_dir


class _OnnxEncoder:
    """Sentence embeddings with onnxruntime + tokenizers: no torch, no
    sentence-transformers. Mean pooling over tokens, L2-normalized -- the
    same recipe sentence-transformers uses for this model."""

    def __init__(self, model_dir=ONNX_DIR):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self._np = np
        self._tok = Tokenizer.from_file(os.path.join(model_dir, "tokenizer.json"))
        self._tok.enable_truncation(max_length=256)
        self._tok.enable_padding(pad_id=0, pad_token="[PAD]")
        self._sess = ort.InferenceSession(os.path.join(model_dir, "onnx", "model.onnx"),
                                          providers=["CPUExecutionProvider"])
        self._inputs = [i.name for i in self._sess.get_inputs()]

    def encode(self, texts, batch_size=128, normalize_embeddings=True, show_progress_bar=False):
        np = self._np
        out = []
        for i in range(0, len(texts), batch_size):
            enc = self._tok.encode_batch(texts[i:i + batch_size])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            hidden = self._sess.run(None, feed)[0]                 # (batch, tokens, 384)
            m = mask[..., None].astype(np.float32)
            pooled = (hidden * m).sum(1) / np.clip(m.sum(1), 1e-9, None)   # mean over real tokens
            if normalize_embeddings:
                pooled = pooled / np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9, None)
            out.append(pooled.astype(np.float32))
            if show_progress_bar:
                print(f"  encoded {min(i + batch_size, len(texts))}/{len(texts)}", end="\r", file=sys.stderr)
        if show_progress_bar:
            print(file=sys.stderr)
        return np.vstack(out)


def _load_encoder(model_name=EMBED_MODEL):
    """ONNX copy in the plugin folder first; sentence-transformers as fallback."""
    if os.path.exists(os.path.join(ONNX_DIR, "onnx", "model.onnx")):
        return _OnnxEncoder(ONNX_DIR), "onnx"
    from sentence_transformers import SentenceTransformer
    return SentenceTransformer(model_name), "sentence-transformers"


class EmbeddingIndex:
    def __init__(self, records, catalog=DEFAULT_CATALOG, model_name=EMBED_MODEL):
        catalog = _dir(catalog)
        import numpy as np
        self.records = records
        self._np = np
        self._model, self.backend = _load_encoder(model_name)
        cache = os.path.join(catalog, "retrieval", "embeddings.npy")
        if os.path.exists(cache) and np.load(cache, mmap_mode="r").shape[0] == len(records):
            self._vecs = np.load(cache)
        else:
            texts = [self._describe(r) for r in records]
            self._vecs = self._model.encode(texts, batch_size=128, normalize_embeddings=True,
                                            show_progress_bar=True)
            np.save(cache, self._vecs)

    @staticmethod
    def _describe(r):
        # Natural-language-ish rendering: "PointLightComponent set intensity (new_intensity: float)"
        return f"{r['class']} {r['method'].replace('_', ' ')} {r['signature']} {r['doc']}"

    def search(self, query, k=10):
        q = self._model.encode([query], normalize_embeddings=True)[0]
        scores = self._vecs @ q                      # cosine, vectors are normalized
        top = self._np.argsort(-scores)[:k]
        return [(self.records[int(i)], float(scores[i])) for i in top]


def hybrid_search(bm25, embed, query, k=10, pool=30):
    """Reciprocal rank fusion of the two rankers' top `pool` lists."""
    fused = {}
    for ranker in (bm25, embed):
        for rank, (r, _) in enumerate(ranker.search(query, pool)):
            fused[r["id"]] = fused.get(r["id"], 0.0) + 1.0 / (60 + rank)
    by_id = {r["id"]: r for r in bm25.records}
    top = sorted(fused.items(), key=lambda kv: kv[1], reverse=True)[:k]
    return [(by_id[rid], score) for rid, score in top]


# ---- one entry point for both runtimes -----------------------------------------
# BM25 always; embeddings when the bundled ONNX model is present (plugin folder)
# or AGENTBRIDGE_EMBED=1 with sentence-transformers installed. Otherwise BM25 only.

_BM25 = None
_EMBED = None
_EMBED_TRIED = False


# The project's own doors come first (2026-09-08). Not method knowledge: a policy
# about the API surface. For Blueprint authoring the engine's BlueprintEditorLibrary
# outranked AgentBridgeBPLibrary in the raw scores and gpt-4.1-mini followed the
# engine path into pin-type guessing every time; the bridge doors exist precisely
# so that path is not needed. Any project's plugin library can be listed here.
PREFER_CLASSES = tuple(c for c in os.environ.get("AGENTBRIDGE_PREFER_CLASSES", "AgentBridgeBPLibrary").split(",") if c)
PREFER_POOL = 3     # rank this many times k, then move preferred-class hits to the front, then cut to k


def prefer(hits, k, classes=PREFER_CLASSES):
    """Stable reorder: hits from preferred classes first, then the rest, cut to k."""
    first = [h for h in hits if h[0]["class"] in classes]
    rest = [h for h in hits if h[0]["class"] not in classes]
    return (first + rest)[:k]


def search_preferred(bm25, embed, query, k=10):
    """The ranking the runtimes use: BM25 or hybrid over a larger pool, then prefer()."""
    pool = k * PREFER_POOL
    hits = hybrid_search(bm25, embed, query, pool) if embed else bm25.search(query, pool)
    return prefer(hits, k)


_LOAD_LOCK = threading.Lock()   # the indexes are built once; a warm-up thread and the first query may race


def warm_up(catalog=DEFAULT_CATALOG):
    """Build the BM25 index and, when the bundled model is present, the
    embedding index. Called once by the MCP server in a background thread at
    start-up (2026-09-11: the first `unreal_find_function` of a session took
    longer than the client's 60 s tool timeout, because the records and the
    ONNX model load on the first call; every later call answered in seconds).
    Safe to call from any thread and more than once."""
    global _BM25, _EMBED, _EMBED_TRIED
    with _LOAD_LOCK:
        if _BM25 is None:
            _BM25 = Bm25Index(load_records(catalog))
        if not _EMBED_TRIED:
            _EMBED_TRIED = True
            # On when the bundled ONNX model is present, or when explicitly requested.
            if os.path.exists(os.path.join(ONNX_DIR, "onnx", "model.onnx")) or os.environ.get("AGENTBRIDGE_EMBED") == "1":
                try:
                    _EMBED = EmbeddingIndex(_BM25.records, catalog)
                except Exception as e:  # missing package, no model, no network
                    _EMBED = None
                    print(f"[retrieval] embeddings unavailable, using BM25 only: {e}", file=sys.stderr)


def ready():
    return _BM25 is not None and _EMBED_TRIED


def find_functions(query, k=10, catalog=DEFAULT_CATALOG):
    """Intent -> top-k method records. Returns a printable string. When a
    warm-up is running in another thread (the MCP server starts one as soon
    as the editor is reachable), the call does not wait for it: the first
    build of a project's embedding index takes minutes, longer than an MCP
    client's tool timeout, so the caller gets a short "still building" answer
    and retries. Without a concurrent warm-up the call builds the index itself."""
    if not ready():
        if not _LOAD_LOCK.acquire(blocking=False):
            return ("the catalog index is still being built for this project (first use: the method "
                    "records and the embedding index take a few minutes); call again in a moment, or "
                    "use catalog_lookup by class name meanwhile")
        try:
            pass
        finally:
            _LOAD_LOCK.release()
        warm_up(catalog)
    return format_hits(search_preferred(_BM25, _EMBED, query, k))


def build_index(catalog=DEFAULT_CATALOG):
    """Everything an agent needs before its first intent search, done up
    front: the method records and, when the ONNX model is bundled, the
    embedding index. Progress goes to stderr, a one-line summary to stdout
    (the Monitor's "Prepare catalog" button runs this and shows both).
    Idempotent: an up-to-date index is rebuilt anyway (the catalog may have
    changed), the model is loaded once."""
    catalog = _dir(catalog)
    t0 = time.time()
    records = build(catalog)
    line = f"{len(records)} method records"
    if os.path.exists(os.path.join(ONNX_DIR, "onnx", "model.onnx")):
        cache = os.path.join(catalog, "retrieval", "embeddings.npy")
        if os.path.exists(cache):
            os.remove(cache)                        # the records changed: never reuse vectors by count alone
        EmbeddingIndex(records, catalog)
        line += ", embeddings built"
    else:
        line += ", no embedding model (BM25 only; run `retrieval.py fetch-onnx` to add it)"
    print(f"catalog index ready: {line} in {time.time() - t0:.0f} s -> {os.path.join(catalog, 'retrieval')}")
    return records


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "search"
    if cmd == "build":
        build()
    elif cmd == "build-index":
        build_index(sys.argv[2] if len(sys.argv) > 2 else None)
    elif cmd == "fetch-onnx":
        fetch_onnx()
    else:
        q = sys.argv[2] if len(sys.argv) > 2 else "set light intensity"
        k = int(sys.argv[3]) if len(sys.argv) > 3 else 10
        print(find_functions(q, k))
        print(f"[backend: {'hybrid/' + _EMBED.backend if _EMBED else 'bm25 only'}]")
