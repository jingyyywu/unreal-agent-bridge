# Retrieval layer evaluation

Query set: `eval_queries.json` (30 intent queries, expected method names).
Metric: hit@k = an expected method appears in the top k.
Catalog: dev project, 2026-09-08.

| # | Ranker | Records | hit@1 | hit@5 | hit@10 | What changed |
|---|---|---|---|---|---|---|
| 0 | name lookup + grep (`catalog_search`) | 40k classes | n/a | n/a | n/a | baseline: returns class names only; `PointLightComponent` not in the first 30 for "Light" |
| 1 | BM25, raw records | 250,396 | 13% | 33% | 43% | one record per method incl. inherited copies and boilerplate |
| 2 | BM25, cleaned records | 13,774 | 37% | 63% | 73% | dedupe to the defining class; stop-methods derived from `Object` / `StructBase`; method name weighted x2 |
| 3 | BM25 + tokenizer (digit split, crude stemming) | 13,774 | 33% | 67% | 77% | `scale3d` -> `scale 3 d` fixed; crude suffix stripping hurt hit@1 (`rotation` -> `rot` vs `rotate`). BM25 ceiling reached: remaining misses are synonyms |
| 4 | Embeddings only (all-MiniLM-L6-v2, cosine) | 13,774 | 47% | 73% | 83% | same records rendered as text; CPU encode 63 s; catches synonyms BM25 cannot (lamp/light, delete/destroy) |
| 5 | Hybrid: reciprocal rank fusion of 3 + 4 (pool 30) | 13,774 | 50% | 83% | 87% | lexical precision + semantic recall; best on every metric |

Remaining misses after run 2 (11 of 30), by cause:
- Tokenizer: `scale` vs `scale3d`; `rotate` vs `rotation` (no stemming).
- Vocabulary gap (synonyms): lamp/light, brighter/intensity, delete/destroy, move/location, find/get, assign/set, "check exists"/does_asset_exist. Beyond BM25; embeddings.
- Answer-key: "read back all nodes" expects `AgentBridgeBPLibrary.dump_graph`, whose doc says nothing about "nodes".

Lessons:
- Record design, not the ranker, made the biggest single move (hit@5 33% -> 63%, runs 1 -> 2).
- Embeddings add what BM25 cannot: synonyms (+6 to +10 points).
- Fusion beats either alone (+10 points over embeddings at hit@5): BM25 keeps exact identifier hits at the top, embeddings supply the paraphrases, RRF merges the two lists.
- Default ranker for users stays BM25 (zero dependencies); embeddings are optional and precomputed per engine version for distribution.

Hybrid misses after run 5 (5 of 30), reviewed:
- 3 were answer-key gaps: `Light.set_brightness`, `Actor.set_actor_transform`, `Actor.add_actor_local_rotation` all complete the intent; added as accepted answers (any method that achieves the intent counts).
- `set_actor_label` at rank 9: in top 10, low.
- `AgentBridgeBPLibrary.dump_graph` for "read back all nodes of a blueprint graph": a real miss. Cause: records carry class doc but NOT the method's own docstring; the scanner keeps only the docstring's first line as the signature. Fix belongs in the scanner (store full method doc) -> records. Expected to move every remaining miss. Backlog.

## Final numbers (run 6, 2026-09-08)

**Run 6 differs from run 5 only in the answer key, not the system.** Three queries gained accepted alternatives that were already ranked 4th (`set_brightness`, `set_actor_transform`, `add_actor_local_rotation`). The hit@5 move 83% -> 93% is a measurement correction. System improvements are runs 1 -> 5 (33% -> 83%). Say it this way in interviews.

| Ranker | hit@1 | hit@5 | hit@10 |
|---|---|---|---|
| BM25 (cleaned records + tokenizer) | 33% | 67% | 77% |
| Embeddings (all-MiniLM-L6-v2) | 53% | 80% | 87% |
| Hybrid (RRF) | 50% | 93% | 97% |

From the first BM25 run on raw records (hit@5 33%) to hybrid on cleaned records (hit@5 93%). Remaining miss: `dump_graph` (needs method docstrings in the catalog).

Distribution decision: ship the embedding model with the plugin as ONNX (Apache 2.0, ~90 MB) and run it on `onnxruntime` + `tokenizers` (~50 MB of pip packages, no torch); an `init` command installs the packages once. Same technique as the 2024 in-engine ONNX style-transfer prototype.

## ONNX backend (2026-09-08, late)

Same model exported to ONNX, run with `onnxruntime` + `tokenizers` (no torch, ~50 MB of packages, model bundled in the plugin folder). Eval numbers identical to the torch backend (BM25 67 / embed 80 / hybrid 93 at hit@5). Record vectors were computed by the torch backend and queried by the ONNX backend, so the two encoders are interchangeable. This is the shipping path.

## Run 7 (2026-09-08): preference for the project's own doors

`retrieval.search_preferred` ranks over a pool of 3k, moves records whose class is in `PREFER_CLASSES` (default `AgentBridgeBPLibrary`, env `AGENTBRIDGE_PREFER_CLASSES`) to the front, then cuts to k. Reason: for Blueprint authoring the engine's `BlueprintEditorLibrary` outranked the bridge doors and gpt-4.1-mini followed it into pin-type guessing; the doors exist so that path is unnecessary. A policy about the API surface, not method knowledge; any plugin library can be listed.

| Ranker | hit@1 | hit@5 | hit@10 |
|---|---|---|---|
| BM25 | 33% | 67% | 77% |
| BM25 + prefer | 43% | 73% | 77% |
| Embeddings | 53% | 80% | 87% |
| Hybrid | 50% | 93% | 97% |
| Hybrid + prefer (what both runtimes use) | 53% | 93% | 97% |

No regression anywhere; the gain is concentrated at hit@1 on Blueprint queries.
