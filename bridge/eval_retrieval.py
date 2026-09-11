"""
eval_retrieval.py -- score retrieval methods on eval_queries.json.

    python eval_retrieval.py            # BM25
Reports hit@1 / hit@5 / hit@10 (a hit = any expected id appears in the top-k)
and prints every miss so the query set and the ranker can be improved.
"""
import json
import os
import sys

import retrieval

HERE = os.path.dirname(os.path.abspath(__file__))


def _matches(result_id, expected):
    """expected 'Class.method' matches exactly; '*.method' matches any class."""
    cls, method = expected.split(".", 1)
    rcls, rmethod = result_id.split(".", 1)
    return rmethod == method and (cls == "*" or rcls == cls)


def evaluate(search_fn, queries, ks=(1, 5, 10)):
    hits = {k: 0 for k in ks}
    misses = []
    for item in queries:
        results = [r["id"] for r, _ in search_fn(item["q"], max(ks))]
        found_at = None
        for i, rid in enumerate(results):
            if any(_matches(rid, e) for e in item["expect"]):
                found_at = i + 1
                break
        for k in ks:
            if found_at is not None and found_at <= k:
                hits[k] += 1
        if found_at is None or found_at > 5:
            misses.append((item["q"], found_at, results[:5]))
    n = len(queries)
    return {k: hits[k] / n for k in ks}, misses


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "bm25"      # bm25 | embed | hybrid | all
    with open(os.path.join(HERE, "eval_queries.json"), encoding="utf-8") as f:
        queries = json.load(f)
    records = retrieval.load_records()
    bm25 = retrieval.Bm25Index(records)
    rankers = {"bm25": bm25.search,
               "bm25+prefer": lambda q, k: retrieval.search_preferred(bm25, None, q, k)}
    if mode in ("embed", "hybrid", "all"):
        embed = retrieval.EmbeddingIndex(records)
        rankers["embed"] = embed.search
        rankers["hybrid"] = lambda q, k: retrieval.hybrid_search(bm25, embed, q, k)
        rankers["hybrid+prefer"] = lambda q, k: retrieval.search_preferred(bm25, embed, q, k)   # what the runtimes use
    names = list(rankers) if mode == "all" else [mode]
    for name in names:
        scores, misses = evaluate(rankers[name], queries)
        print(f"{name:6s} on {len(queries)} queries:  " + "  ".join(f"hit@{k}={v:.0%}" for k, v in scores.items()))
        if mode != "all":
            print()
            for q, at, top in misses:
                print(f"MISS (rank {at}): {q}")
                for rid in top:
                    print(f"      {rid}")
