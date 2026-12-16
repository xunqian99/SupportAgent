"""Check claims and ownership using unrelated names and hand-authored evidence."""

import pytest

from techresearch.support import evidence_brief

from .test_s4_section_scope import packet, publish

VERSION = "support-grounded-v27"


async def show(source, fact, claim, q):
    data, entries = packet(source, question=q)
    data["limits"] = {"brief": {"facts": [fact + " [D1.1]"]}}
    return await publish(data, entries, claim + " [D1.1]\nEND", version=VERSION)


@pytest.mark.parametrize(
    "amount,unit,ok", [("7.0", "秒", True), ("7", "毫秒", False), ("8", "秒", False)]
)
async def test_unit_bound_to_same_default(amount, unit, ok):
    answer, _ = await show(
        "audio_delay ¶\n\nDefault: 7.0.\n\nThe delay in seconds between sounds.",
        "audio_delay 默认 7 秒",
        f"audio_delay 控制播放间隔，默认 {amount} {unit}",
        "audio_delay 默认多久？",
    )
    assert ("播放间隔" in answer) == ok


@pytest.mark.parametrize("owner,ok", [("SoundBank", True), ("Unrelated", False)])
async def test_qualified_method_only_if_user_supplied(owner, ok):
    answer, _ = await show(
        "new_track\n\n(\n\n)\n\n[source]\n\n#\n\nCreates a track.\n\nReturn type\n\nTrackObject",
        "new_track() 返回新建的 TrackObject",
        owner + ".new_track() 的返回类型是 TrackObject",
        "SoundBank.new_track() 的作用和返回类型是什么？",
    )
    assert ("返回类型" in answer) == ok
    assert "Unrelated" not in answer


@pytest.mark.parametrize(
    "question",
    [
        "只有入库说明，昨天各仓库分别收货几次，怎么验证？",
        "只提供系统指南，能确定昨晚哪个请求用时最长吗？如何查证？",
        "仅凭部署资料，能判断上周哪个服务的请求错误率最高吗？如何比较？",
    ],
)
def test_request_is_not_an_imperative(question):
    assert (
        evidence_brief.document_system(VERSION, {"question": question}) == evidence_brief.CHECK_PLAN
    )


@pytest.mark.parametrize(
    "claim,ok",
    [
        ("find_notes() 的类型为 Optional[list[NoteObject]]，可返回空值", True),
        ("find_notes() 的类型为 Optional[list[OrderObject]]，可返回空值", False),
        ("find_notes() 的类型为 Optional[list[NoteObject]] [D3]，可返回空值", False),
    ],
)
async def test_nested_return_type_is_data_not_a_citation(claim, ok):
    answer, quotes = await show(
        "find_notes ( ) [source] # Find notes.\n\nReturn type\n\nOptional [list[ NoteObject ]]",
        "find_notes() 返回可选的笔记列表",
        claim,
        "find_notes() 的返回类型？",
    )
    assert ("可返回空值" in answer) == ok
    assert "D3" not in quotes and "[D3]" not in answer


async def test_nested_qualified_type_allows_its_visible_leaf():
    answer, _ = await show(
        "get_files ( ) [source] # Get files.\nReturn type\nOptional [list[ catalog.FileObject ]]",
        "get_files() 可返回文件列表",
        "get_files() 的类型为 Optional[list[catalog.FileObject]]，即 FileObject 列表或 None",
        "get_files() 返回什么？",
    )
    assert "FileObject 列表" in answer


async def test_only_if_cannot_be_inferred_from_a_sufficient_condition():
    answer, _ = await show(
        "print_now ( ) [source] # Print the page if it is marked for printing.",
        "print_now 会打印已标记的页面",
        "print_now 仅在页面标记为打印时才打印它",
        "print_now 的行为？",
    )
    assert "仅在" not in answer and "标记为打印时" in answer
