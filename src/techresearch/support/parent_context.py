"""Budgeted, local evidence selection after the single hybrid ranking pass."""

from collections import Counter, defaultdict

from .agent import MAX_RETRIEVAL_DOCUMENTS

POLICY = "adaptive_parent_v1"
EXTRA_TOKENS = 1024


def verified_groups(entries, parents):
    """Resolve database coordinates to prompt-local labels *after* catalog filtering."""
    groups = defaultdict(list)
    for entry in entries:
        c = entry["citation"]
        version, artifact = c.get("source_version_id"), c.get("artifact_id")
        span = parents.get((version, artifact, c.get("chunk_id")))
        if artifact and version and span and span[0] <= c["start"] < c["end"] <= span[1]:
            groups[version, artifact, span].append((c["start"], entry["id"]))
    return [[label for _, label in sorted(rows)] for rows in groups.values() if len(rows) > 1]


def _direct(pool, limit, branches):
    # Keep the strongest overall match and one reranked representative of
    # each otherwise unrepresented branch. Fill remaining places in rank order.
    ids = set()
    keep = set()
    if pool:
        keep.add(pool[0]["chunk_id"])
    for group in branches:
        if len(keep) >= limit:
            break
        if keep.isdisjoint(group):
            best = next((h for h in pool if h["chunk_id"] in group), None)
            if best:
                keep.add(best["chunk_id"])
    for h in pool:
        if len(keep) >= limit:
            break
        keep.add(h["chunk_id"])
    result = []
    for h in pool:
        key = h["chunk_id"]
        if key in keep and key not in ids:
            result.append(h)
            ids.add(key)
    return result


def _continuation(seed, neighbor):
    left, right = sorted((seed, neighbor), key=lambda row: row["start"])
    if left["end"] < right["start"]:
        return False
    return not left["text"].rstrip().endswith((".", "!", "?", "。", "！", "？", "；", ";"))


def select_parent_evidence(pool, ranked, context, branches, counter, *,
                           slots=MAX_RETRIEVAL_DOCUMENTS, extra_tokens=EXTRA_TOKENS):
    """Spend on whole children, with a fresh coverage decision at each step."""
    from .retrieval import same_passage

    def redundant(candidate, chosen):
        # Overlap relative to the shorter text can hide an entire definition
        # behind a short tail. Judge coverage of the prospective neighbor itself.
        if not same_passage(candidate, chosen):
            return False
        overlap = min(candidate["end"], chosen["end"]) - max(candidate["start"], chosen["start"])
        return (candidate["text"] == chosen["text"]
                or overlap * 2 >= candidate["end"] - candidate["start"])

    result = _direct(pool, min(ranked, slots), branches)
    options = []
    for seed in result:
        key = seed["chunk_id"]
        topics = {i for i, group in enumerate(branches) if key in group}
        for item in context.get(key, ()):
            if item["source_version_id"] != seed["source_version_id"]:
                continue
            if any(redundant(item, h) for h in result):
                continue
            cost = counter.count(item["text"])
            if 0 < cost <= extra_tokens:
                options.append((seed, item, topics, cost))
    used_sources, used_seeds, covered = Counter(), Counter(), set()

    def priority(option):
        seed, item, topics, cost = option
        distance = max(0, item["start"] - seed["end"], seed["start"] - item["end"])
        return (
            len(topics - covered), -used_sources[seed["source_version_id"]], -used_seeds[seed["chunk_id"]],
            _continuation(seed, item), seed.get("rerank_score", seed.get("retrieval_score")) or 0,
            -distance, item["start"] < seed["start"], -cost,
        )

    while options and len(result) < slots:
        seed, item, topics, cost = max(options, key=priority)
        result.append(dict(item, context_for=seed["chunk_id"], context_tokens=cost))
        covered.update(topics)
        used_sources[seed["source_version_id"]] += 1
        used_seeds[seed["chunk_id"]] += 1
        extra_tokens -= cost
        options = [o for o in options if o[3] <= extra_tokens and not redundant(o[1], item)]
    return result
