"""Live driver orchestration contracts with explicit in-memory boundaries.

The provider, worker, store and report adapters are controlled component
fixtures. Temporary JSON files verify durability only; no model, PostgreSQL,
Docker, broker or historical acceptance files are accessed.
"""

from __future__ import annotations

import importlib
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def route(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "live"))
    driver = importlib.import_module("support_bailian_three_round_check")
    recording = importlib.import_module("support_bailian_recording")
    assertions = importlib.import_module("support_three_round_assertions")
    worker = importlib.import_module("techresearch.worker")
    events = importlib.import_module("techresearch.support.events")
    reports = importlib.import_module("techresearch.support.reports")
    configuration, sessions = SimpleNamespace(support_environments=[]), object()
    scope = SimpleNamespace(
        driver=driver, worker=worker, configuration=configuration, sessions=sessions,
        output=tmp_path, receipt=driver.initial_receipt(), timeline=[], messages=[], providers=[],
        failure=None, fresh_tasks=[],
    )
    task = {"task_id": "controlled-fresh-task-3", "request_id": "controlled-followup-request",
            "pg_row": {"id": "controlled-fresh-task-3", "status": "completed",
                       "worker_id": "controlled-worker"},
            "observed_at": "2026-11-30T10:00:00+00:00"}

    def new_completed_task(label):
        scope.timeline.append("fresh-task")
        scope.fresh_tasks.append(deepcopy(task))
        return deepcopy(task)

    scope.lab = SimpleNamespace(environment_id="controlled-environment", queue="controlled.queue",
                                new_completed_task=new_completed_task)

    class Store:
        def __init__(self, selected_sessions, *, catalog):
            assert selected_sessions is sessions

        def create_conversation(self, owner_id, title):
            scope.timeline.append("create-conversation")
            return {"id": "controlled-fresh-conversation"}

        def append_user_message(self, owner_id, title, question, client_message_id, **kwargs):
            number = len(scope.messages) + 1
            scope.timeline.append(f"accept-{number}")
            accepted = {"run_id": f"controlled-run-{number}", "conversation_id": "controlled-conversation",
                        "context_revision": 0 if number == 1 else 1,
                        "message": {"role": "user", "content": question},
                        "context_snapshot": deepcopy(kwargs.get("context_patch", {}))}
            accepted["conversation_id"] = kwargs.get("conversation_id") or "controlled-reused-title-conversation"
            scope.messages.append(deepcopy(accepted))
            return accepted

    class ReportService:
        def __init__(self, selected_sessions):
            assert selected_sessions is sessions

        def create(self, owner_id, run_id):
            return {"markdown": "Controlled saved report", "html": "<p>Controlled saved report</p>"}

    def provider_factory(selected, *, run_id, round_number):
        assert selected is configuration
        value = SimpleNamespace(requests=[], calls=[])
        scope.providers.append(value)
        return value

    def execute(run_id):
        number = int(run_id.rsplit("-", 1)[-1])
        scope.timeline.append(f"worker-{number}")
        provider = worker.Bailian(configuration)
        provider.calls.append({"kind": "controlled-provider-attempt", "status": "completed"})
        if scope.failure == "worker":
            raise RuntimeError("controlled worker failure")
        return {"run_id": run_id, "status": "awaiting_input" if number == 1 else "completed"}

    def saved_round(store, selected_sessions, owner_id, accepted, provider, result, number):
        scope.timeline.append(f"snapshot-{number}")
        if scope.failure == "snapshot":
            raise RuntimeError("controlled snapshot failure")
        status = "awaiting_input" if number == 1 else "completed"
        return {"round": number, "accepted": deepcopy(accepted), "model_requests": [], "events": [],
                "snapshot": {"conversation": {"context_revision": 0 if number == 1 else 1},
                             "runs": [{"id": accepted["run_id"], "status": status}]}}

    def check_rounds(rounds, *, environment_id):
        assert len(rounds) == 3 and environment_id == scope.lab.environment_id
        scope.timeline.append("checked-three-rounds")

    def untouched_settings():
        pytest.fail("The original worker settings must not be invoked by this component fixture")

    def untouched_sessions(*args):
        pytest.fail("The original worker session factory must not be invoked")

    def untouched_provider(*args):
        pytest.fail("The original model factory must not be invoked")

    monkeypatch.setattr(worker, "settings", untouched_settings)
    monkeypatch.setattr(worker, "make_sessions", untouched_sessions)
    monkeypatch.setattr(worker, "Bailian", untouched_provider)
    scope.originals = {name: getattr(worker, name) for name in ("settings", "make_sessions", "Bailian")}
    monkeypatch.setattr(worker, "support_run", SimpleNamespace(run=execute))
    monkeypatch.setattr(events, "SupportEventStore", Store)
    monkeypatch.setattr(reports, "SupportReportService", ReportService)
    monkeypatch.setattr(recording, "make_recording_bailian", provider_factory)
    monkeypatch.setattr(assertions, "check_three_rounds", check_rounds)
    monkeypatch.setattr(driver, "_saved_round", saved_round)
    return scope


def run(route):
    return route.driver._run_three_rounds(
        route.configuration, route.sessions, "controlled-account", route.lab,
        route.output, route.receipt, [],
    )


def assert_original_dependencies_restored(route):
    assert all(getattr(route.worker, name) is original for name, original in route.originals.items())
    assert route.receipt["worker_dependencies_restored"] is True


def test_new_completed_task_is_created_and_saved_before_third_message_and_worker(route):
    run(route)
    assert len(route.fresh_tasks) == 1, "Follow-up must observe new real work rather than only the first task"
    assert route.timeline.index("worker-2") < route.timeline.index("fresh-task")
    assert route.timeline.index("fresh-task") < route.timeline.index("accept-3") < route.timeline.index("worker-3")
    path = route.output / "fresh-task-before-round-3.json"
    assert path.is_file(), "The new task's actual receipt must be retained before the third round"
    assert json.loads(path.read_text(encoding="utf-8")) == route.fresh_tasks[0]
    assert route.receipt["followup_task"] == route.fresh_tasks[0]
    assert "checked-three-rounds" in route.timeline
    assert_original_dependencies_restored(route)


def test_each_actual_attempt_explicitly_creates_a_new_conversation_before_first_message(route):
    run(route)
    assert "create-conversation" in route.timeline, "A reused title can retain an earlier Lab environment"
    assert route.timeline.index("create-conversation") < route.timeline.index("accept-1")
    assert {item["conversation_id"] for item in route.messages} == {"controlled-fresh-conversation"}


@pytest.mark.parametrize("failure", ["worker", "snapshot", "write"])
def test_worker_and_saving_failures_restore_all_original_worker_dependencies(route, monkeypatch, failure):
    route.failure = failure
    if failure == "write":
        original_write = route.driver.write_json

        def fail_round_file(path, value, **kwargs):
            if path.name == "round-1.json":
                raise OSError("controlled round publication failure")
            return original_write(path, value, **kwargs)

        monkeypatch.setattr(route.driver, "write_json", fail_round_file)
    with pytest.raises((RuntimeError, OSError)):
        run(route)
    assert_original_dependencies_restored(route)
    assert route.fresh_tasks == [] and "worker-3" not in route.timeline
