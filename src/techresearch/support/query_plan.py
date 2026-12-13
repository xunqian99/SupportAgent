"""Conservative search hints for the online document planner. No new calls."""

import re

_SETTING = re.compile(r"(?<![A-Za-z0-9_.-])[a-zA-Z][a-zA-Z0-9]*(?:[_.][a-zA-Z0-9]+){1,6}(?![A-Za-z0-9_.-])")
_FOLLOWUP = re.compile(r"^(?:那|那么)?(?:它|这个参数|该参数|此配置|该配置|这个配置)(?:的|怎么|如何|是否|能|有|默认|呢|[？?])")


def plan(state, room):
    question = state["question"].strip()
    if (not question or len(question) > 240 or room < 1
            or any(c in question for c in ("\n", "`", "://", "/", "=", "[", "{", "\\"))):
        return None
    if _FOLLOWUP.match(question) and not _SETTING.search(question):
        history = state.get("messages", [])
        if history and history[-1].get("role") == "user" and history[-1].get("content") == state["question"]:
            history = history[:-1]
        for message in reversed(history):
            if message.get("role") != "user":
                continue
            context = state.get("confirmed_context", {})
            if message.get("environment_id") != context.get("environment_id"):
                break
            prior = message.get("content", "")
            if len(prior) > 300 or any(item in prior for item in ("://", "/", "@", "=")):
                break
            settings = set(_SETTING.findall(prior))
            if len(settings) == 1 and len(next(iter(settings))) <= 80:
                return {"mode": "rewrite", "topics": [f"{settings.pop()} {question}"]}
            break
    # Only split independent, explicitly delimited configuration questions.
    topics = [text.strip() for text in re.split(r"[？?；;]", question) if text.strip()]
    if 2 <= len(topics) <= min(3, room):
        names = [_SETTING.findall(topic) for topic in topics]
        if all(len(row) == 1 for row in names) and len({row[0] for row in names}) == len(topics):
            return {"mode": "split", "topics": topics}
    return None


def select_query(query, question, hint, observations, budget):
    """Suggest a focused query and a default limit for a split action."""
    if not hint or (query.strip() != question.strip() and query.strip() not in hint["topics"]):
        return query, "direct", None
    topics = hint["topics"]
    used = {
        item["query"].strip() for item in observations
        if item.get("kind") == "retrieval" and isinstance(item.get("query"), str)
    }
    pending = [topic for topic in topics if topic not in used]
    if query.strip() not in topics:
        query = pending[0] if pending else topics[-1]
    limit = None
    if hint["mode"] == "split" and pending:
        # Recalculate from distinct evidence after every search. Fewer or
        # duplicate hits leave more room for the next topic.
        share = max(1, budget["remaining_document_slots"] // len(pending))
        if share < budget["default_per_query_limit"]:
            limit = share
    return query, hint["mode"], limit
