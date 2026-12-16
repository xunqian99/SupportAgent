"""Contrasts for v21. No live calls or measured user questions."""

import pytest

from techresearch.support import grounded_answer as ga

from .test_s4_section_scope import packet, publish

NEW = "support-grounded-v21"


async def show(question, source, claim, *, fmt=NEW):
    data, entries = packet(source, question=question)
    return await publish(data, entries, claim + " [D1.1]\nEND", version=fmt)


@pytest.mark.parametrize("defect", ["", "opposite", "other", "live", "negation_elsewhere", "user"])
async def test_current_in_a_defined_state_does_not_describe_a_live_machine(defect):
    question = "waiting for film 这个状态表示什么？"
    source = "waiting for film : The printer is not currently printing a picture."
    claim = "waiting for film 表示打印机当前没有在打印图片"
    if defect == "opposite":
        source = source.replace("not currently", "currently")
    if defect == "other":
        source = source.replace("waiting for film", "loading film")
    if defect == "live":
        claim = "这台打印机当前没有在打印图片"
    if defect == "negation_elsewhere":
        source = source.replace("not currently", "currently") + " paused : Not currently printing."
    if defect == "user":
        claim = claim.replace("打印机", "我们现场的打印机")
    text, quotes = await show(question, source, claim)
    assert ("没有在打印" in text) == bool(quotes) == (not defect)
    if not defect:
        assert (
            "没有在打印" not in (await show(question, source, claim, fmt=ga.DECLARATION_FORMAT))[0]
        )


@pytest.mark.parametrize(
    "source,ok",
    [
        ("Import of JPG images is only allowed if the mode is batch.", True),
        ("JPG files are only accepted when the mode is batch.", True),
        ("JPG files are accepted if the mode is batch.", False),
        ("JPG files are not only accepted when the mode is batch.", False),
        ("JPG files are only accepted when the mode is not batch.", False),
        ("JPG files are only accepted when the mode is batch or preview.", False),
        ("JPG files are only accepted if the mode is batch and the user is verified.", False),
        ("JPG files are accepted. PNG files are only accepted when the mode is batch.", False),
        ("JPG files are accepted. PNG files are accepted only if the mode is batch.", False),
    ],
)
async def test_exclusivity_binds_subject_and_condition_to_one_sentence(source, ok):
    text, _ = await show("JPG 可以导入吗？", source, "JPG 文件只有在模式为 batch 时才允许导入")
    assert ("允许导入" in text) == ok


@pytest.mark.parametrize("defect", ["", "absent", "wrong_subject", "other", "stronger"])
async def test_a_warning_is_not_a_mandatory_action(defect):
    source = "Rotate can move the image, but please be very careful as it may result in distortion."
    claim = "Rotate 可以移动图像，但可能造成失真，使用时须非常小心"
    if defect == "absent":
        source = "Rotate can move the image."
    if defect == "wrong_subject":
        source = source.replace("Rotate", "Crop")
    if defect == "other":
        source = source.replace(", but", ". When using Crop,")
    if defect == "stronger":
        claim = claim.replace("可能", "必然")
    text, _ = await show("Rotate 有何风险？", source, claim)
    assert ("失真" in text) == (not defect)
    assert "须非常" not in text


@pytest.mark.parametrize("defect", ["", "plain", "opposite", "different", "protocol", "disjoint"])
async def test_acronym_possessive_requires_the_same_named_operation_and_precondition(defect):
    source = "Push uses TCPs send_frame method. This has no effect unless net_ready is enabled."
    claim = "Push 使用 TCP 的 send_frame 方法，未启用 net_ready 时不会生效"
    if defect == "plain":
        source = source.replace("TCPs", "TCP")
    if defect == "opposite":
        source = source.replace("no effect", "an effect")
    if defect == "different":
        source = source.replace("send_frame", "read_frame")
    if defect == "protocol":
        source = source.replace("TCPs", "HTTPs")
        claim = claim.replace("TCP", "HTTP")
    if defect == "disjoint":
        source = source.replace("This", "Another operation")
    text, _ = await show("Push 的作用是什么？", source, claim)
    assert ("send_frame" in text) == (defect in ("", "plain"))


TITLE = "Earlier text.\n\nstation_label\n\n(\n\nstring\n\n)\n\n#"
BODY = (
    "Specifies the Radio label. The device name is used if this parameter is set to "
    "the empty string '' (which is the default). This parameter is ignored if the device "
    "was not built with Radio support."
)
QUESTION = "station_label 留空时怎么处理？不支持 Radio 呢？"
DEFAULT = "station_label 设为空字符串 ''（默认值）时，使用设备名称作为 Radio 名称"
IGNORE = "设备未包含 Radio 支持时，该参数被忽略"


@pytest.mark.parametrize("claim", [DEFAULT, IGNORE])
@pytest.mark.parametrize("defect", ["", "unverified", "other", "gap", "forged", "opposite"])
async def test_typed_setting_context_is_verified_for_each_claim(claim, defect):
    title = TITLE if defect != "other" else TITLE.replace("station_label", "station_band")
    body = BODY
    if defect == "opposite":
        body = body.replace("the default", "not the default").replace("not built", "built")
    data, entries = packet(title, body, question=QUESTION)
    if defect == "unverified":
        entries[0]["citation"]["position_verified"] = False
    if defect == "forged":
        data["evidence_catalog"][0]["citation"]["passages"]["D1.1"] = "station_label"
    edges = [] if defect == "gap" else [("ver", "file", len(title), len(title) + 2)]
    text, quotes = await publish(
        data, entries, claim + " [D2.1]\nEND", version=NEW, boundaries=edges
    )
    if defect:
        assert not quotes
    else:
        assert "station_label" in text and "[D1][D2]" in text
        assert quotes["D2"][0]["quote"] == BODY


@pytest.mark.parametrize("claim", [IGNORE, DEFAULT])
async def test_within_one_chunk_the_attached_header_is_exact(claim):
    joined = "More details. " + TITLE + "\n\n" + BODY
    data, entries = packet(joined, question=QUESTION)
    labels = data["evidence_catalog"][0]["citation"]["passages"]
    label = next(key for key, text in labels.items() if "Specifies" in text)
    assert "station_label" not in labels[label]
    text, quotes = await publish(data, entries, f"{claim} [{label}]\nEND", version=NEW)
    assert "station_label" in text and quotes["D1"][0]["quote"].startswith("station_label")


@pytest.mark.parametrize(
    "ask",
    [
        "昨天下午同时在用的工位数峰值多少",
        "昨晚同时被占用的设备数最大有多少",
        "昨日并发使用的许可证最高有几份",
    ],
)
async def test_peak_occupancy_requires_a_baseline_and_coverage(ask):
    data, catalog = packet("Operating manual.", question=f"仅凭说明，{ask}？")
    data["limits"] = {"needs_observations": True}
    draft = "无法确定 [LIMIT]\n核对注册总量和每日在线数取最大 [CHECK]\nEND"
    text, quotes = await publish(data, catalog, draft, version=NEW)
    assert "注册总量" not in text and "在线数" not in text
    assert all(part in text for part in ("期初", "峰值", "采样", "在用"))
    assert not quotes


async def test_subjects_outside_the_conditional_clause_do_not_bind_the_guard():
    source = (
        "After open() a job returns a handle. "
        "It is executed only when triggered and must be triggered."
    )
    claim = "open() 之后任务返回 handle，必须 trigger，只有被 trigger 才执行"
    text, _ = await show("open() 后怎样执行任务？", source, claim)
    assert "必须 trigger" in text


@pytest.mark.parametrize("fault", ["opposite", "unsupported", "ambiguous", "second_value"])
async def test_default_identity_must_not_justify_an_arbitrary_result(fault):
    body = BODY
    text = DEFAULT
    if fault == "opposite":
        text = text.replace("使用设备", "不使用设备")
    if fault == "unsupported":
        text = text.replace("设备名称", "用户密码")
    if fault == "ambiguous":
        body += " Otherwise the empty string is not the default."
    if fault == "second_value":
        text += "，同时复制所有数据"
    data, entries = packet(TITLE, body, question=QUESTION)
    edges = [("ver", "file", len(TITLE), len(TITLE) + 2)]
    result, _ = await publish(data, entries, text + " [D2.1]\nEND", version=NEW, boundaries=edges)
    assert "station_label" not in result


@pytest.mark.parametrize(
    "source",
    [
        "JPG files are only rejected if the mode is batch.",
        "JPG files are only accepted when the mode is batch_v2.",
        "JPG files are only accepted if the mode is batch, provided it is approved.",
        "For example, JPG files are only accepted if the mode is batch.",
    ],
)
async def test_necessary_condition_cannot_reverse_the_action_or_drop_another_guard(source):
    text, _ = await show("JPG 可以导入吗？", source, "JPG 文件只有在模式为 batch 时才允许导入")
    assert "允许导入" not in text


@pytest.mark.parametrize(
    "source",
    [
        "waiting for film : The printer is not currently offline.",
        "waiting for film : The printer is not currently printing a picture unless it is paused.",
        "waiting for film : The printer is not currently reading a disk.",
    ],
)
async def test_a_keyword_alone_does_not_validate_the_defined_state(source):
    text, _ = await show(
        "waiting for film 表示什么？", source, "waiting for film 表示打印机当前没有在打印图片"
    )
    assert "打印图片" not in text


@pytest.mark.parametrize("word", ["占用率", "占用时长", "每人同时占用上限", "并发使用的平均数量"])
async def test_other_measures_do_not_get_peak_occupancy_advice(word):
    from techresearch.support.question_coverage import measurement_advice

    assert measurement_advice("上周最大" + word + "是多少？", occupancy=True) is None


@pytest.mark.parametrize("suffix", ["不会造成失真", "不可能造成失真", "可能造成失真并删除照片"])
async def test_warning_cannot_introduce_contradictions_or_new_consequences(suffix):
    source = "Rotate can move the image, but please be careful as it may result in distortion."
    claim = f"Rotate 可以移动图像，但{suffix}，使用时须小心"
    text, _ = await show("Rotate 有什么风险？", source, claim)
    assert "失真" not in text


@pytest.mark.parametrize("defect", ["other", "mismatch", "evidence", "mixed"])
async def test_ambiguous_or_unverified_scope_cannot_borrow_a_condition(defect):
    source = (
        "Attach uses TCPs send_fragment method. This has no effect unless load_data is enabled."
    )
    claim = "Attach 使用 TCP 的 send_fragment 方法，未启用 load_data 时不会生效"
    if defect == "other":
        source = source.replace("Attach", "Detach")
    if defect == "mismatch":
        source = source.replace("load_data", "save_data")
    data, entries = packet(source, question="Attach 怎么生效？")
    if defect == "evidence":
        entries[0]["citation"]["position_verified"] = False
    if defect == "mixed":
        source = source.replace("TCPs send_fragment", "TCPs another_method via UDPs send_fragment")
        data, entries = packet(source, question="Attach 怎么生效？")
    result, _ = await publish(data, entries, claim + " [D1.1]\nEND", version=NEW)
    assert "send_fragment" not in result


async def test_occupancy_does_not_retain_a_misleading_data_source():
    data, entries = packet("User manual.", question="只有手册，昨晚设备同时占用峰值是多少？")
    data["limits"] = {"needs_observations": True}
    draft = "无法判断 [LIMIT]\n核对在线设备记录，选择最大值 [CHECK]\nEND"
    result, _ = await publish(data, entries, draft, version=NEW)
    assert "在线设备" not in result and "期初" in result


@pytest.mark.parametrize("variation", ["additional_condition", "double_negative", "advice"])
async def test_an_ignored_parameter_requires_the_correct_condition(variation):
    text = {
        "additional_condition": "设备未包含 Radio 支持且已断开时，该参数被忽略",
        "double_negative": "设备并非未包含 Radio 支持时，该参数被忽略",
        "advice": "设备未包含 Radio 支持时，该参数被忽略，建议删除配置",
    }[variation]
    data, entries = packet(TITLE, BODY, question=QUESTION)
    edges = [("ver", "file", len(TITLE), len(TITLE) + 2)]
    result, _ = await publish(data, entries, text + " [D2.1]\nEND", version=NEW, boundaries=edges)
    assert "被忽略" not in result


@pytest.mark.parametrize(
    "prefix", ["当前未", "当前并未", "当前没有", "暂时未", "目前没有", "此时并未"]
)
@pytest.mark.parametrize("reversed_source", [False, True])
async def test_activity_negation_remains_aligned_with_variations(prefix, reversed_source):
    source = "paused: The camera is not currently recording video."
    if reversed_source:
        source = source.replace("not currently", "currently")
    text, _ = await show("paused 指什么？", source, f"paused 表示相机{prefix}录制视频")
    assert ("录制视频" in text) is not reversed_source


@pytest.mark.parametrize("prefix", ["只有", "只在", "仅在", "唯有"])
@pytest.mark.parametrize(
    "action,ok",
    [("will only be loaded", True), ("will not only be loaded", False), ("will be loaded", False)],
)
async def test_only_in_a_modal_predicate(prefix, action, ok):
    source = f"TIF files {action} if the format is raw."
    text, _ = await show("TIF 有何限制？", source, f"TIF {prefix}格式为 raw 时才会载入")
    assert ("载入" in text) == ok


@pytest.mark.parametrize("negative", ["缺少", "没有", "缺乏", "未启用", "无"])
@pytest.mark.parametrize("positive_source", [False, True])
async def test_missing_support_cannot_be_interpreted_as_available(negative, positive_source):
    body = BODY.replace("not built", "built") if positive_source else BODY
    data, entries = packet(TITLE, body, question=QUESTION)
    edges = [("ver", "file", len(TITLE), len(TITLE) + 2)]
    text, _ = await publish(
        data,
        entries,
        f"设备{negative} Radio 支持时，该参数被忽略 [D2.1]\nEND",
        version=NEW,
        boundaries=edges,
    )
    assert ("忽略" in text) is not positive_source


@pytest.mark.parametrize(
    "source,ok",
    [
        ("The file name is used if display_name is an empty string.", True),
        ("The file name is used if display_name is not an empty string.", False),
        ("The file name is used if display_name is an empty string or invalid.", False),
        (
            "The file name is used if display_name is an empty string. Another name is used if display_name is an empty string.",
            False,
        ),
    ],
)
async def test_string_condition_needs_one_unambiguous_positive_source(source, ok):
    text, _ = await show(
        "display_name 为空怎么办？", source, "display_name 为空字符串时会使用文件名"
    )
    assert ("使用文件名" in text) == ok


@pytest.mark.parametrize("polarity", ["positive", "negative"])
@pytest.mark.parametrize("transfer", [True, False])
async def test_frozen_development_pairs(polarity, transfer):
    from scripts.audit_manual_clauses import CASES, TRANSFER, check, read

    for row in read(TRANSFER if transfer else CASES):
        outcome = await check(row, NEW, polarity)
        assert outcome["shown"] == (polarity == "positive"), row["topic"]
        if polarity == "positive":
            assert outcome["cited"], row["topic"]


@pytest.mark.parametrize("switch", ["enabled", "disabled", "turned on", "turned off"])
@pytest.mark.parametrize("requested", ["启用", "关闭"])
async def test_switch_direction_is_part_of_the_precondition(requested, switch):
    statement = f"设备 Scan 只能在{requested}配对时使用"
    source = f"Scan can only be used when pairing is {switch}."
    result, _ = await show("Scan 有什么限制？", source, statement)
    assert (statement in result) == ((requested == "启用") == (switch in {"enabled", "turned on"}))


@pytest.mark.parametrize("condition", ["not enabled", "enabled or disabled", "optional"])
async def test_only_and_an_unresolved_toggle_are_insufficient(condition):
    source = f"Scan can only be used when pairing is {condition}."
    result, _ = await show("Scan 有什么限制？", source, "设备 Scan 只能在启用配对时使用")
    assert "启用配对" not in result
