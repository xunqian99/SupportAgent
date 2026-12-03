"""D3 actual-worker shutdown defect: deterministic async client ownership."""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel

from techresearch.config import Settings
from techresearch.providers import Bailian, ProviderError


class Reply(BaseModel):
    answer: str


@pytest.fixture
def model(monkeypatch):
    state = {"failure": None, "entered": asyncio.Event(), "release": asyncio.Event(), "wait": False}

    class Model:
        def __init__(self, **kwargs):
            state["kwargs"] = kwargs
            if state["failure"] == "constructor":
                raise ValueError("explicit constructor fixture")

        def bind(self, **kwargs):
            return self

        async def ainvoke(self, *args, **kwargs):
            state["entered"].set()
            if state["wait"]:
                await state["release"].wait()
            if state["failure"] == "supplier":
                raise RuntimeError("explicit supplier fixture")
            return SimpleNamespace(content='{"answer":null}' if state["failure"] == "parse" else '{"answer":"ok"}', usage_metadata={"total_tokens": 1})

    monkeypatch.setattr("techresearch.providers.ChatOpenAI", Model)
    state["provider"] = Bailian(Settings(_env_file=None, dashscope_api_key="test-client-owner-only"))
    return state


async def test_generate_closes_its_explicit_http_client_before_return(model):
    assert (await model["provider"].generate("system", "prompt", Reply)).answer == "ok"
    client = model["kwargs"].get("http_async_client")
    assert isinstance(client, httpx.AsyncClient), "decision adapter must own an explicit HTTP client instead of leaving SDK defaults alive"
    assert client.is_closed


@pytest.mark.parametrize("failure", ["constructor", "supplier", "parse"])
async def test_generate_closes_owned_http_client_on_every_failure(model, failure):
    model["failure"] = failure
    with pytest.raises(ProviderError):
        await model["provider"].generate("system", "prompt", Reply)
    client = model["kwargs"].get("http_async_client")
    assert isinstance(client, httpx.AsyncClient) and client.is_closed


async def test_generate_preserves_external_client_ownership(model):
    async with httpx.AsyncClient() as client:
        model["provider"].client = client
        await model["provider"].generate("system", "prompt", Reply)
        assert model["kwargs"].get("http_async_client") is client
        assert not client.is_closed


async def test_generate_cancellation_waits_for_owned_http_client_close(model):
    model["wait"] = True
    task = asyncio.create_task(model["provider"].generate("system", "prompt", Reply))
    try:
        await asyncio.wait_for(model["entered"].wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        client = model["kwargs"].get("http_async_client")
        assert isinstance(client, httpx.AsyncClient) and client.is_closed
    finally:
        model["release"].set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
