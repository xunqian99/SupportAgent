"""Environment sharing must not manufacture scope, values or missing evidence."""

import json
from copy import deepcopy

import pytest

from techresearch.support.observation_encoding import (
    compose_observation_view,
    expand_compose_observations,
)

ENV = "registered-environment-" * 12


class CharacterCounter:
    def count(self, value):
        return len(value)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def example():
    rows = [{
        "observation_id": f"o{index}", "kind": "tool", "environment_id": ENV,
        "observed_at": f"2026-12-02T01:00:0{index}+00:00", "owner_id": "private-owner",
        "arguments": {"environment_id": ENV, "since": "2026-12-02T00:00:00Z"},
        "result": {"environment_id": ENV, "status": "ok", "values": [True, 1, 1.0, None, "🙂"]},
    } for index in range(3)]
    rows[2]["result_metadata"] = rows[2].pop("result")
    rows[2].update(log_entries=[{"index": 2, "value": {"task_id": "task"}}], omitted_log_count=6)
    return rows


def encoded():
    value = {"observations": deepcopy(example()), "observation_encoding": "shared-environment-v2",
             "observation_common_fields": {"environment_id": ENV}, "observation_common_paths": {
                 "/environment_id": [0, 1, 2], "/arguments/environment_id": [0, 1, 2],
                 "/result/environment_id": [0, 1], "/result_metadata/environment_id": [2],
             }}
    for row in value["observations"]:
        del row["environment_id"]
        del row["arguments"]["environment_id"]
        del row.get("result", row.get("result_metadata"))["environment_id"]
    return value


def test_explicit_paths_restore_full_prompt_without_changing_times_owners_types_or_omitted_logs():
    prompt = {**encoded(), "question": "untrusted /owner_id is data", "provided_history": [{"environment_id": "older"}]}
    before = deepcopy(prompt)
    restored = expand_compose_observations(prompt)
    assert canonical(restored) == canonical(example())
    assert prompt == before
    assert [type(v) for v in restored[0]["result"]["values"]] == [bool, int, float, type(None), str]
    assert restored[2]["omitted_log_count"] == 6 and len(restored[2]["log_entries"]) == 1


@pytest.mark.parametrize("case", [
    "unknown_version", "missing_common", "missing_paths", "unknown_path", "owner_path", "alias",
    "missing_parent", "scalar_parent", "existing_root", "existing_nested", "root_subset",
    "duplicate", "unordered", "negative", "out_of_bounds", "bool", "float", "string", "empty",
    "not_list", "one_row", "empty_common", "bool_common", "extra_common", "v1_paths", "half_plain",
])
def test_invalid_encoding_cannot_create_or_overwrite_a_field(case):
    data = encoded()
    paths = data["observation_common_paths"]
    if case == "unknown_version":
        data["observation_encoding"] = "shared-environment-v999"
    elif case == "missing_common":
        del data["observation_common_fields"]
    elif case == "missing_paths":
        del data["observation_common_paths"]
    elif case in {"unknown_path", "owner_path"}:
        paths["/result/unknown" if case == "unknown_path" else "/owner_id"] = [0]
    elif case == "alias":
        data["observation_aliases"] = {}
    elif case == "missing_parent":
        del data["observations"][0]["arguments"]
    elif case == "scalar_parent":
        data["observations"][0]["arguments"] = None
    elif case == "existing_root":
        data["observations"][0]["environment_id"] = ENV
    elif case == "existing_nested":
        data["observations"][0]["arguments"]["environment_id"] = ENV
    elif case == "root_subset":
        paths["/environment_id"] = [0, 1]
    elif case in {"duplicate", "unordered", "negative", "out_of_bounds", "bool", "float", "string", "empty", "not_list"}:
        paths["/arguments/environment_id"] = {
            "duplicate": [0, 0], "unordered": [1, 0], "negative": [-1], "out_of_bounds": [3],
            "bool": [True], "float": [1.0], "string": ["1"], "empty": [], "not_list": (0, 1),
        }[case]
    elif case == "one_row":
        data["observations"] = data["observations"][:1]
    elif case == "empty_common":
        data["observation_common_fields"]["environment_id"] = ""
    elif case == "bool_common":
        data["observation_common_fields"]["environment_id"] = True
    elif case == "extra_common":
        data["observation_common_fields"]["owner_id"] = "another-owner"
    elif case == "v1_paths":
        data["observation_encoding"] = "shared-environment-v1"
    elif case == "half_plain":
        del data["observation_encoding"]
    before = deepcopy(data)
    with pytest.raises(ValueError, match="invalid_observation_encoding"):
        expand_compose_observations(data)
    assert data == before


@pytest.mark.parametrize("different", [None, True, 1, 1.0, "other-environment", ""])
def test_only_exact_string_values_are_shared_and_all_other_nested_values_remain(different):
    rows = example()
    rows[0]["arguments"]["environment_id"] = different
    rows[1]["result"]["environment_id"] = different
    before = deepcopy(rows)
    packed = compose_observation_view(rows, CharacterCounter())
    assert packed["observation_encoding"] == "shared-environment-v2"
    assert canonical(expand_compose_observations(packed)) == canonical(before)
    assert rows == before


def test_representation_selection_keeps_plain_and_v1_when_their_complete_region_is_smaller():
    for rows, expected in [([{"environment_id": "x"}, {"environment_id": "x"}], None),
                           ([{"environment_id": ENV}, {"environment_id": ENV}], "shared-environment-v1"),
                           (example(), "shared-environment-v2")]:
        before = deepcopy(rows)
        packed = compose_observation_view(rows, CharacterCounter())
        assert packed.get("observation_encoding") == expected
        assert canonical(expand_compose_observations(packed)) == canonical(rows)
        assert rows == before
        assert len(json.dumps(packed, ensure_ascii=False, separators=(",", ":"))) <= len(
            json.dumps({"observations": rows}, ensure_ascii=False, separators=(",", ":")))


def test_representation_ties_retain_plain_even_when_repetition_exists():
    class TieCounter:
        def count(self, _):
            return 1

    rows = example()
    assert compose_observation_view(rows, TieCounter()) == {"observations": rows}


def timed():
    rows = example()
    for index, row in enumerate(rows):
        row["observed_at"] = "2026-12-02T01:00:00.123456789+00:00" * 4 + str(index)
        row["captured_at"] = row["observed_at"]
        result = row.get("result", row.get("result_metadata"))
        result["observed_at"] = row["observed_at"]
    return rows


def test_exact_time_aliases_preserve_individual_source_times_and_never_merge_capture_or_window():
    rows = timed()
    before = deepcopy(rows)
    packed = compose_observation_view(rows, CharacterCounter())
    assert packed["observation_aliases"] == {
        "/result/observed_at": {"from": "/observed_at", "rows": [0, 1]},
        "/result_metadata/observed_at": {"from": "/observed_at", "rows": [2]},
    }
    assert canonical(expand_compose_observations(packed)) == canonical(rows)
    assert all(row["captured_at"] == rows[index]["captured_at"] for index, row in enumerate(packed["observations"]))
    assert rows == before
    # Similar-looking values and semantically equal timestamps remain literal.
    rows[0]["result"]["observed_at"] += "Z"
    rows[1]["result"]["observed_at"] = None
    alternate = compose_observation_view(rows, CharacterCounter())
    assert canonical(expand_compose_observations(alternate)) == canonical(rows)
    assert alternate["observations"][0]["result"]["observed_at"] == rows[0]["result"]["observed_at"]
    assert alternate["observations"][1]["result"]["observed_at"] is None
    rows[0]["observed_at"] = "2026-12-02T01:00:00Z"
    rows[0]["result"]["observed_at"] = "2026-12-02T01:00:00+00:00"
    equivalent_time = compose_observation_view(rows, CharacterCounter())
    assert equivalent_time["observations"][0]["result"]["observed_at"] == "2026-12-02T01:00:00+00:00"
    assert canonical(expand_compose_observations(equivalent_time)) == canonical(rows)


@pytest.mark.parametrize("mutation", [
    "unknown_path", "unknown_from", "extra_field", "missing_from", "duplicate", "bool_index",
    "missing_source", "null_source", "empty_source", "missing_parent", "existing_target", "empty_aliases",
])
def test_time_aliases_cannot_create_times_or_overwrite_existing_fields(mutation):
    data = compose_observation_view(timed(), CharacterCounter())
    aliases = data["observation_aliases"]
    descriptor = aliases["/result/observed_at"]
    if mutation == "unknown_path":
        aliases["/captured_at"] = aliases.pop("/result/observed_at")
    elif mutation == "unknown_from":
        descriptor["from"] = "/captured_at"
    elif mutation == "extra_field":
        descriptor["extra"] = "unsafe"
    elif mutation == "missing_from":
        del descriptor["from"]
    elif mutation == "duplicate":
        descriptor["rows"] = [0, 0]
    elif mutation == "bool_index":
        descriptor["rows"] = [True]
    elif mutation == "missing_source":
        del data["observations"][0]["observed_at"]
    elif mutation == "null_source":
        data["observations"][0]["observed_at"] = None
    elif mutation == "empty_source":
        data["observations"][0]["observed_at"] = ""
    elif mutation == "missing_parent":
        del data["observations"][0]["result"]
    elif mutation == "existing_target":
        data["observations"][0]["result"]["observed_at"] = data["observations"][0]["observed_at"]
    elif mutation == "empty_aliases":
        data["observation_aliases"] = {}
    before = deepcopy(data)
    with pytest.raises(ValueError, match="invalid_observation_encoding"):
        expand_compose_observations(data)
    assert data == before
