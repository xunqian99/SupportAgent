"""Serial DashScope budget guard for the one-shot SupportAgent evaluation.

One integer unit equals 0.5 microyuan. Reserve before dispatch, charge the
provider's usage at uncached list rates, retain the reserve on unknown usage.
The ledger records only counters, model, case id and stop events.
"""

import json

import httpx

UNITS = 2_000_000
CAP = 6 * UNITS
CHAT = "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
EMBED = "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
RERANK = "https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank"
MODELS = {CHAT: "qwen4-max", EMBED: "text-embedding-v4", RERANK: "qwen3-rerank"}


class BudgetStop(httpx.HTTPError):
    """Do not submit another request during this evaluation."""


def charge(model, usage):
    if not isinstance(usage, dict):
        return None
    total = usage.get("total_tokens")
    if type(total) is not int or total <= 0:
        return None
    if model in (MODELS[EMBED], MODELS[RERANK]):
        return total
    counts = usage.get("input_tokens"), usage.get("output_tokens")
    if model != MODELS[CHAT] or not all(type(n) is int and n >= 0 for n in counts):
        return None
    if sum(counts) != total:
        return None
    return 20 * counts[0] + 60 * counts[1]


class BudgetClient(httpx.AsyncClient):
    def __init__(self, ledger, *, cap=CAP, **kwargs):
        if type(cap) is not int or not 0 < cap <= 12 * UNITS:
            raise ValueError("invalid evaluation budget")
        self.cap = cap
        super().__init__(timeout=45, follow_redirects=False, **kwargs)
        self.ledger = ledger
        ledger.touch(exist_ok=False)
        self.spent = 0
        self.sent = 0
        self.pending = None
        self.stopped = None
        self.case = None

    def bind(self, case, calls):
        self.settle()
        self.case, self.calls = case, calls

    def _record(self, event, **details):
        row = dict(case=self.case, event=event, n=self.sent, spent=self.spent, **details)
        with self.ledger.open("a", encoding="utf8") as stream:
            stream.write(json.dumps(row, allow_nan=False) + "\n")

    def _stop(self, reason):
        if not self.stopped:
            self.stopped = reason
            self._record("stop", reason=reason)

    def settle(self):
        if self.pending is None:
            return
        model, reserve, pos = self.pending
        self.pending = None
        entry = self.calls[pos] if len(self.calls) == pos + 1 else {}
        actual = charge(model, entry.get("usage")) if entry.get("model") == model else None
        self.spent += reserve if actual is None else actual
        self._record("settle", model=model, charge=actual, reserved=reserve)
        if actual is None:
            self._stop("unknown_usage")
        elif actual > reserve:
            self._stop("reserve_exceeded")
        elif self.spent >= self.cap:
            self._stop("budget")

    async def send(self, request, **kwargs):
        self.settle()
        if self.stopped:
            raise BudgetStop(self.stopped)
        url = str(request.url)
        model = MODELS.get(url)
        body = json.loads(request.content)
        if not self.case or request.method != "POST" or not model or model != body.get("model"):
            self._stop("unexpected_request")
            raise BudgetStop(self.stopped)
        # UTF-8 bytes deliberately overestimate input tokens. Allow extra
        # framing, plus replicated query text for document pair scoring.
        size = len(request.content) + 2048
        if url == CHAT:
            key = "max_completion_tokens" if "max_completion_tokens" in body else "max_tokens"
            body[key] = min(body.get(key, 4096), 4096)
            headers = request.headers.copy()
            headers.pop("content-length", None)
            request = httpx.Request(
                "POST", url, json=body, headers=headers, extensions=request.extensions
            )
            reserve = 20 * size + 60 * 4096
        elif url == RERANK:
            data = body["input"]
            reserve = size + len(data["documents"]) * (len(data["query"].encode()) + 512)
        else:
            reserve = size
        if self.spent + reserve > self.cap:
            self._stop("budget")
            raise BudgetStop(self.stopped)
        self.pending = model, reserve, len(self.calls)
        self.sent += 1
        self._record("reserve", model=model, reserved=reserve)
        kwargs["follow_redirects"] = False
        response = await super().send(request, **kwargs)
        if not response.is_success:
            # Raise before Bailian._post can retry a transient response.
            await response.aclose()
            self._stop(f"http_{response.status_code}")
            raise BudgetStop(self.stopped)
        return response
