"""Formal retrieval comparison rejects unsupported legacy experiment options.

The complete-v2 route fixture supplies explicit component doubles. These tests
make no database, provider, network or human-review claims. The supported
``all``/``none`` route retains its existing successful routing regression.
"""

from __future__ import annotations

import pytest

from techresearch import cli

from .test_s6_bound_execute_routing import execute_route as execute_route


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ["vector", "hybrid", "agent"])
async def test_formal_comparison_rejects_unsupported_scheme_before_loader_and_settings(execute_route, scheme):
    route = execute_route
    route.args.scheme = scheme
    with pytest.raises(ValueError):
        await cli.support_evaluate(route.args)
    assert route.calls == [], "Rejected options must not read reviewed cases or external settings"
    assert route.providers == [] and route.runners == []
    assert not route.args.output.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("ablation", ["no-decomposition", "no-followup", "no-compression"])
async def test_formal_comparison_rejects_unsupported_ablation_before_loader_and_settings(execute_route, ablation):
    route = execute_route
    route.args.ablation = ablation
    with pytest.raises(ValueError):
        await cli.support_evaluate(route.args)
    assert route.calls == [], "Rejected options must not read reviewed cases or external settings"
    assert route.providers == [] and route.runners == []
    assert not route.args.output.exists()
