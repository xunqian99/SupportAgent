"""All requests in these checks terminate in a local mock transport."""

import json

import httpx
import pytest

from scripts.support_usage_budget import CAP, CHAT, EMBED, RERANK, BudgetClient, BudgetStop
from techresearch.config import Settings
from techresearch.providers import Bailian, ProviderError


def client(tmp_path, response=200):
    sent = []

    def stub(request):
        sent.append(json.loads(request.content))
        return httpx.Response(response, json={})

    c = BudgetClient(tmp_path / "ledger.jsonl", transport=httpx.MockTransport(stub))
    calls = []
    c.bind("test", calls)
    return c, sent, calls


@pytest.mark.parametrize(
    "url,model,usage,cost",
    [
        (CHAT, "qwen4-max", dict(input_tokens=100, output_tokens=10, total_tokens=110), 2600),
        (EMBED, "text-embedding-v4", dict(total_tokens=303), 303),
        (RERANK, "qwen3-rerank", dict(total_tokens=8221), 8221),
    ],
)
async def test_shared_ceiling_and_true_usage(tmp_path, url, model, usage, cost):
    c, sent, calls = client(tmp_path)
    async with c:
        body = dict(model=model, input={"query": "x", "documents": ["a" * 350] * 30})
        await c.post(url, json=body)
        assert len(sent) == 1 and (url != CHAT or sent[0]["max_tokens"] == 4096)
        calls.append(dict(model=model, usage=usage))
        c.settle()
        assert c.spent == cost and not c.stopped
        c.spent = CAP - 1
        with pytest.raises(BudgetStop):
            await c.post(url, json=body)
        assert len(sent) == 1 and c.stopped


@pytest.mark.parametrize(
    "usage",
    [None, {}, dict(total_tokens=95), dict(input_tokens=-1, output_tokens=3, total_tokens=2)],
)
async def test_unmetered_call_stops_before_next_request(tmp_path, usage):
    c, sent, calls = client(tmp_path)
    async with c:
        await c.post(CHAT, json={"model": "qwen4-max"})
        calls.append(dict(model="qwen4-max", usage=usage))
        with pytest.raises(BudgetStop):
            await c.post(CHAT, json={"model": "qwen4-max"})
        assert len(sent) == 1 and c.stopped and c.spent > 0


async def test_retryable_failure_is_never_retried(tmp_path):
    c, sent, _ = client(tmp_path, 503)
    async with c:
        p = Bailian(Settings(_env_file=None, dashscope_api_key="dummy"), c)
        c.bind("test", p.calls)
        with pytest.raises(ProviderError):
            await p.embed(["one"])
        c.settle()
        assert c.stopped and len(sent) == len(p.calls) == 1


async def test_over_reserve_prevents_further_requests(tmp_path):
    c, sent, calls = client(tmp_path)
    async with c:
        await c.post(EMBED, json={"model": "text-embedding-v4", "input": ["one"]})
        calls.append(dict(model="text-embedding-v4", usage=dict(total_tokens=12000)))
        with pytest.raises(BudgetStop):
            await c.post(CHAT, json={"model": "qwen4-max"})
        assert c.stopped == "reserve_exceeded" and len(sent) == 1


async def test_no_other_endpoints_or_models(tmp_path):
    c, sent, _ = client(tmp_path)
    async with c:
        with pytest.raises(BudgetStop):
            await c.post("https://example.com", json={"model": "qwen4-max"})
        assert not sent and c.stopped


@pytest.mark.parametrize("cap", [None, 0, True, 1.2, 2 * CAP + 1])
def test_invalid_batch_caps_cannot_enable_spending(tmp_path, cap):
    with pytest.raises(ValueError):
        BudgetClient(tmp_path / "invalid", cap=cap)


async def test_explicit_limit_is_local_to_one_batch(tmp_path):
    sent = []

    def respond(request):
        sent.append(request.url)
        return httpx.Response(200, json={})

    async with BudgetClient(tmp_path / "custom", cap=2 * CAP, transport=httpx.MockTransport(respond)) as c:
        calls = []
        c.bind("local", calls)
        c.spent = CAP
        await c.post(EMBED, json=dict(model="text-embedding-v4"))
        calls.append(dict(model="text-embedding-v4", usage=dict(total_tokens=50)))
        c.settle()
        assert not c.stopped and c.spent == CAP + 50
        c.spent = 2 * CAP - 1
        with pytest.raises(BudgetStop):
            await c.post(EMBED, json=dict(model="text-embedding-v4"))
        assert len(sent) == 1
