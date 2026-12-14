"""Recognize redundant reads within one run, without caching across calls."""

import re

from .checkpoints import request_hash
from .diagnostic_contracts import TOOL_ARGUMENTS

_RESAMPLE = re.compile(
    r"复查|复采|再次|再查|重查|连续|持续(?:观察|检查|采样)|轮询|定时|每隔|多次|[两二三四五六七八九十\d]次"
    r"|延迟|耗时|响应时间|时延|时间序列|\b(?:poll|repeat|again|twice|times|latency|duration|interval|resample)\b",
    re.IGNORECASE,
)
_COMPARE = re.compile(r"前后|变化|趋势|对比|比较|重新采样|\b(?:trend|compare|change)\b", re.I)


def repeated_samples(question, action, observations, context):
    """Return the last two matching receipts only if their payloads agree."""
    if action.tool_name not in TOOL_ARGUMENTS or _RESAMPLE.search(question):
        return []
    env = context.get("environment_id")
    if not env or (action.arguments or {}).get("environment_id") != env:
        return []
    samples = []
    for observation in reversed(observations):
        if (observation.get("kind") != "tool" or observation.get("tool_name") != action.tool_name
                or observation.get("environment_id") != env or observation.get("arguments") != action.arguments):
            continue
        result = observation.get("result")
        if (not isinstance(result, dict) or result.get("status") != "ok" or result.get("truncated")
                or result.get("error_code") or not observation.get("observation_id") or not result.get("observed_at")):
            return []
        # Keep timestamps inside log entries. Only the envelope time can change.
        data = {k: v for k, v in result.items() if k not in {"observed_at", "latency_ms", "attempts", "status"}}
        if not data:
            return []
        # For comparisons a fresh timestamp is evidence even if the reading is unchanged.
        if _COMPARE.search(question):
            data["observed_at"] = result["observed_at"]
        samples.append((observation["observation_id"], request_hash(data)))
        if len(samples) == 2:
            if samples[0][1] == samples[1][1] and samples[0][0] != samples[1][0]:
                return [samples[1][0], samples[0][0]]
            break
    return []
