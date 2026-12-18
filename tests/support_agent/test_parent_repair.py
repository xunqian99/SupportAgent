"""Parent-only regressions for mixed questions, observations and evidence repair."""
import json

import pytest

from techresearch.providers import ProviderError
from techresearch.support.full_review import AnswerAssembler, FullReview
from techresearch.support.parent_context import _direct
from techresearch.support.parent_site import site_need, site_notice
from techresearch.support.semantic_rag import ParentRetrievalPlan

from .test_parent_missing import PARENT, route
from .test_parent_return_value import render
from .test_s4_full_review import check, coverage
from .test_s4_grounded_answer import deltas
from .test_s4_semantic_rag import PROFILE, QUERY_VECTOR, decision, make, seed

MIXED = "如何显示文件名，昨晚那次运行列出了几个文件？"


@pytest.mark.parametrize("outcome", ["ok", "timeout", "empty", "no_hits", "pure"])
async def test_mixed_stream_and_fallback(session_factory, users, outcome):
    if outcome != "no_hits":
        seed(session_factory, users[0], [("Use the listing option to display file names.", QUERY_VECTOR)], profile=PROFILE)
    plan = dict(**decision(), evidence_requirements=["显示文件名的方法"])
    reply = "" if outcome == "empty" else "[Q1] 用列表选项显示文件名 [D1.1]\n"
    reply += "[Q1] 无法确定实际文件数，访问 https://unsafe.test 查看 77 个文件 [LIMIT]\n"
    reply += "[Q1] 核对密码、手机号和全部账号 [CHECK]\nEND"
    agent, provider, events = make(session_factory, users[0], plan, reply, support_rag_pipeline=PARENT)
    generate = provider.generate
    reviews = []

    async def generate_review(system, prompt, schema):
        if "evidence_requirements" in schema.model_fields:
            return await generate(system, prompt, schema)
        reviews.append(json.loads(prompt))
        if outcome == "timeout":
            raise ProviderError("unavailable")
        return schema(checks=[check(1)], coverage=[coverage(1, 1)])

    provider.generate = generate_review
    result = await agent.run("如何显示文件名？" if outcome == "pure" else MIXED)
    assert result.answer == deltas(events)
    if outcome in ("ok", "pure"):
        assert "[D1]" in result.answer and result.citations[0]["supporting_quotes"]
    if outcome != "pure":
        assert "现场" in result.answer and "文件" in result.answer and "脱敏" in result.answer
        assert "[D" not in result.answer.split("\n\n")[-1] and result.status == "partial"
    else:
        assert "现场" not in result.answer
    assert len(reviews) <= 1 and len(provider.plans) == 1
    assert not any(s in result.answer + str(reviews) for s in ["unsafe.test", "密码", "手机号", "77 个", "[LIMIT]"])


def planner(**kwargs):
    data = dict(**decision(), missing_evidence=[], evidence_requirements=["读取返回值"])
    return ParentRetrievalPlan.model_validate({**data, **kwargs})


@pytest.mark.parametrize("cancel", [True, False])
async def test_source_change_withdraws_facts_and_cancellation_stops_even_the_notice(monkeypatch, cancel):
    r = render(["Files can be listed."])
    r.site = site_need(MIXED)
    changed = False

    async def revalidate():
        nonlocal changed
        changed = True
        return []

    async def source():
        yield "可以列出文件 [D1.1]\nEND"

    async def reviewed(*args):
        return dict(status="reviewed", charged_step=True, review=dict(checks=[check(1)], coverage=[]))

    r.revalidate = revalidate
    monkeypatch.setattr("techresearch.support.full_review._request", reviewed)
    result = [s async for s in r.reviewed_stream(source(), None, {}, None, None, lambda: cancel and changed)]
    assert changed and r.summary["status"] == "source_changed" and not r.witnesses
    if cancel:
        assert result == []
    else:
        assert len(result) == 1 and "[D1]" not in result[0] and result[0].endswith(site_notice("files"))


def test_single_valid_knowledge_query_survives_and_unsafe_ones_do_not():
    q = "上次登录花了多久？调用的返回值如何读取？"
    for value, expected in [("read return value", True), ("https://invalid.test", False),
                            ("api_key=abc", False), (q, False), ("", False)]:
        plan = planner(strategy="subquestions", queries=[value]).checked(q)
        assert plan["queries"] == ([value] if expected else [])
        assert plan["strategy"] == ("hypothetical" if expected else "direct")


@pytest.mark.parametrize("question,rerank", [
    ("上次连接了几次，subscribe 返回什么？", "subscribe 返回什么"),
    ("What does read return, and how many files were listed in my last run?", "What does read return"),
    ("subscribe 返回什么，如何连接？", "subscribe 返回什么，如何连接？"),
])
async def test_mixed_retrieval_focuses_single_rerank(session_factory, users, question, rerank):
    seed(session_factory, users[0], [("The function returns a number.", QUERY_VECTOR)], profile=PROFILE)
    plan = dict(**decision("subquestions", "return value"), evidence_requirements=["返回值"])
    agent, provider, _ = make(session_factory, users[0], plan, "END", support_rag_pipeline=PARENT)
    await agent.run(question)
    assert provider.embed_calls == [[question, "return value"]]
    assert [query for query, _ in provider.rerank_calls] == [rerank]


@pytest.mark.parametrize("qualifier,ok", [("loader", True), ("other", False)])
def test_zero_parameters_qualified_callback(qualifier, ok):
    r = render(["load function\n\nload receives no parameters."], title="Components loader")
    rv, _ = r.prepare(f"{qualifier} 的 load 函数不接受任何参数，即参数数量为 0 [D1.1]\nEND")
    assert bool(rv.bound) == ok


@pytest.mark.parametrize("name,ok", [("get_keys", True), ("other_keys", False)])
def test_only_same_named_overloads_can_prove_the_subject(name, ok):
    r = render([f"function get_keys ( array $a ): array\n\nfunction {name} ( array $a , int $x ): array\n\n",
                "Returns all keys."], title="PHP get_keys")
    rv, _ = r.prepare("get_keys 返回全部键 [D2.1]\nEND")
    assert bool(rv.bound) == ok


@pytest.mark.parametrize("question,fields,needed,omit", [
    ("最后一批哪些消息没送达？", ["未送达记录标识"], "送达回执", "未送达记录标识"),
    ("输出里哪些行重复了？", ["重复行的内容", "行号"], "各行", "重复行的内容"),
    ("昨天哪些请求尚未绑定？", ["未绑定请求名称", "容量"], "绑定状态", "未绑定请求名称"),
    ("哪些行被截断了，各少多少字节？", ["被截断的行号", "截断前字节数", "截断后字节数"], "各行", "被截断的行号"),
    ("导入前后哪些编号变了？", ["操作前编号", "操作后编号"], "稳定", ""),
    ("昨晚导出清单漏了哪些文件？", ["当前文件清单", "导出列表"], "导出时", "当前文件清单"),
    ("重启后哪些文件丢了？", ["重启前文件清单", "挂载点"], "重启后", ""),
    ("切换后还有几台实例仍读旧版？", ["实例清单", "各自版本"], "目标版本", ""),
    ("改造后各菜单项高度变了多少？", ["之前高度", "之后高度"], "同一视口", ""),
    ("上次转换编码后哪些变得相同？", ["原始编码清单"], "转换后", ""),
    ("切换后当前工作目录和栈顶是什么？", ["目标目录参数"], "实际工作目录", "目标目录参数"),
    ("两次切换后目录栈最上面是什么，工作目录呢？", ["目标路径"], "实际工作目录", "目标路径"),
    ("已知目标版本为 3.1，升级后还有几台在读旧版？", ["各节点版本"], "各节点版本", "切换的目标版本"),
    ("这批任务每台机器实际跑了几个？", ["调度目标"], "实际运行", "调度目标"),
    ("导出的表有几行拼接后是空串？", ["客户字段原始值"], "空串标记", "客户字段原始值"),
])
async def test_minimum_observations(session_factory, users, question, fields, needed, omit):
    text, _ = await route(session_factory, users[0], ["操作记录"], fields, question=question)
    assert needed in text
    if omit:
        assert omit not in text


@pytest.mark.parametrize("source,claim", [
    ("load receives no parameters.", "load 不接收任何参数（0 个）"),
    ("The function requires at least two arguments, and no more than 10 arguments.", "函数至少需要 2 个参数"),
    ("{+\\|-}r 设置 （ + ） 或清除 （ - ） 只读文件属性。", "r 表示只读文件属性，+r 设置、-r 清除。"),
    ("function take_items ( array $items , bool $preserve_keys = false ): array",
     '{"subject":"preserve_keys","relation":"default_value","value":false,"evidence":"D1.1"}'),
    ("function take_items ( array $items ): array\n\nReturns a new array.", "take_items 返回新数组"),
])
async def test_equivalent_claim_needs_review(source, claim):
    r = render(source.split("\n\n"), title="PHP take_items")
    line = claim if claim.startswith("{") else claim + (" [D2.1]" if "\n\n" in source else " [D1.1]")
    rv, _ = r.prepare(line + "\nEND")
    assert rv.bound
    if "\n\n" in source:
        assert rv.packet["claims"][0]["evidence"] == ["D2.1", "D1.1"]
    assert claim[:6] not in await r._fallback(rv)


@pytest.mark.parametrize("source,claim", [
    ("load receives no parameters.", "load 接收 1 个参数"),
    ("load receives no parameters.", "fetch 接收 0 个参数"),
    ("load receives no required parameters.", "load 接收 0 个参数"),
    ("load receives no required parameters.", "load 不接收任何参数（0 个）"),
    ("The CONCAT function requires at least two arguments.", "CONCAT 不 至少需要 2 个参数"),
    ("The CONCAT function requires at least two arguments.", "OTHER 函数至少需要 2 个参数"),
    ("/s <time> number of seconds (between -1 and 60)", "/t <time> 最大值为 60 秒"),
    ("{+\\|-}r 设置 （ + ） 或清除 （ - ） 只读属性。", "r 表示隐藏属性，+r 设置、-r 清除"),
    ("创建目录。默认情况下禁用的命令扩展允许创建中间目录。", "创建目录，默认启用的命令扩展允许创建中间目录"),
    ("Use at least two arguments.", "最多需要 2 个参数"),
    ("Use at least two arguments.", "至少需要 2 毫秒"),
    ("{+\\|-}h 设置或清除隐藏属性。", "+r 设置、-r 清除"),
    ("function take_other ( array $x ): array\n\nReturns a new array.", "take_items 返回新数组"),
])
def test_never_rescue_a_different_subject_or_value(source, claim):
    r = render(source.split("\n\n"), title="PHP take_items")
    rv, _ = r.prepare(claim + (" [D2.1]" if "\n\n" in source else " [D1.1]") + "\nEND")
    assert not rv.bound


@pytest.mark.parametrize("source,claim", [
    ("The number of seconds (between -1 and 99999) to wait.", "可填的最大值为 99999 秒"),
    ("更新日志\n\n版本 说明 7.4.0 允许不带参数调用，之前版本至少需要一个参数。",
     "自 PHP 7.4.0 起允许不带参数调用，之前版本至少需要一个参数。"),
    ("创建目录或子目录。 默认情况下启用的命令扩展允许您创建中间目录。", "创建目录或子目录，默认启用的命令扩展允许创建中间目录。"),
    ("bigint if expression is of the varchar(max) , nvarchar(max) data types; otherwise, int .",
     "varchar(30) 不属于 varchar(max)、nvarchar(max)，因此返回 int"),
])
async def test_preserve_verified_equivalences_only_after_review(source, claim):
    r = render([source])
    r.binder.question = "varchar(30) 的返回类型是什么？"
    label = "D1.1"
    rv, _ = r.prepare(f"{claim} [{label}]\nEND")
    assert rv.bound
    assert claim not in await r._fallback(rv)


@pytest.mark.parametrize("source,claim", [
    ("The number of seconds (between -1 and 99999) to wait.", "最小值为 99999 秒"),
    ("The number of seconds (between -1 and 99999) to wait.", "最大值为 99999 毫秒"),
    ("版本 说明 7.4.0 允许不带参数调用。", "自 7.5.0 起允许不带参数调用"),
    ("bigint if expression is of the varchar(max) data types; otherwise, int .", "varchar(30) 返回 bigint"),
    ("function other ( bool $preserve_keys = false ): array",
     '{"subject":"preserve_keys","relation":"default_value","value":false,"evidence":"D1.1"}'),
    ("function take_items ( bool $preserve_keys = true ): array",
     '{"subject":"preserve_keys","relation":"default_value","value":false,"evidence":"D1.1"}'),
    ("示例\n\nfunction take_items ( bool $preserve_keys = false ): array",
     '{"subject":"preserve_keys","relation":"default_value","value":false,"evidence":"D1.1"}'),
    ("mode\n\nWhen mode is omitted or has a value of 1 (default), the result is rounded.",
     '{"subject":"mode","relation":"default_value","value":0,"evidence":"D1.1"}'),
    ("mode\n\nWhen flag is omitted or has a value of 0 (default), the result is rounded.",
     '{"subject":"mode","relation":"default_value","value":0,"evidence":"D1.1"}'),
    ("The FOO function requires at least three arguments.", "FOO 至少需要 2 个参数，少于两个会报错"),
])
def test_do_not_swap_boundary_or_default(source, claim):
    r = render([source], title="PHP take_items")
    line = claim if claim.startswith("{") else claim + " [D1.1]"
    assert not r.prepare(line + "\nEND")[0].bound


@pytest.mark.parametrize("question", [
    "我昨天看过手册，如何显示文件名？",
    "我想了解命令，我的环境应该如何确认运行了多少次？",
    "昨天看了手册想知道函数返回什么，它有几个参数？",
    "我的程序里如何调用这个函数，它返回什么？",
    "昨天计数器已经显示 12 次，函数返回什么？",
    "我昨天读了文档，昨天文档里所说的参数是什么？",
    "What does my function return by default, and what is the argument type?",
    "Where can I save files, and what can go wrong if my app quits?",
    "如果我的进程中断了会返回什么，如何接收通知？",
])
def test_document_questions_without_an_observation(question):
    assert site_need(question) is None


@pytest.mark.parametrize("name,version,expected", [
    ("take_items", "7.4.0", True), ("other_items", "7.4.0", False), ("take_items", "7.3.0", False),
])
def test_changelog_must_match_the_declaration_and_not_an_example(name, version, expected):
    r = render(["function take_items ( array $items ): array\n\n",
                "更新日志\n\n版本 说明 7.4.0 允许不带参数调用，之前版本至少需要一个参数。\n\n示例\n\n示例 7.3.0"],
               title="PHP take_items")
    draft = f"{name} 自 PHP {version} 起允许不带参数调用，之前版本至少需要一个参数 [D2.1]\nEND"
    rv, _ = r.prepare(draft)
    assert bool(rv.bound) == expected
    if expected:
        assert rv.packet["claims"][0]["evidence"] == ["D2.1", "D1.1"]


async def test_only_quote_a_complete_return_sentence_without_a_signature():
    original = "Takes an input array and returns a new array with the order reversed."
    r = render([" array\n\n" + original + "\n\n"], title="PHP take_items")
    r.binder.question = "take_items 返回怎样的数组？"
    rv, _ = r.prepare("take_items 返回新数组 [D1.1]\nEND")
    assert rv.packet["claims"][0]["text"] == f"原文写道“{original}”"
    assert original not in await r._fallback(rv)
    r.binder.question = "other_items 返回什么？"
    assert not r.prepare("take_items 返回新数组 [D1.1]\nEND")[0].bound


def test_keeps_one_expansion_leader_inside_the_direct_limit():
    pool = [dict(chunk_id=i) for i in range(5)]
    assert [r["chunk_id"] for r in _direct(pool, 3, [[3]])] == [0, 1, 3]


def test_single_knowledge_clause_can_ask_for_named_resource_types():
    from techresearch.support.parent_site import document_query

    assert document_query("控制器更新哪两种资源，最后一次发布有几台实例？") == "控制器更新哪两种资源"


def test_reject_foreign_quote_without_losing_independently_checked_facts():
    r = render(["Two pods may share a volume.\n\n", "Access modes"])
    r.requirements = {"Q1": "共享条件"}
    rv, _ = r.prepare("[Q1] 可以共享卷 [D1.1]\n[Q1] 限定访问模式 [D2.1]\nEND")
    assert rv.allowed == {"C1": ["S1"], "C2": []}
    bad = FullReview(checks=[check(1), check(2, "partial", "quote", "S1")], coverage=[coverage(1, 1, 2)])
    checked = FullReview.model_validate(rv.evaluate(bad)["review"])
    assert checked.checks[1].action == "drop"
    assert checked.coverage[0].status == "partial" and checked.coverage[0].claim_ids == ["C1"]
    assert AnswerAssembler(r.binder, rv).assemble(checked) == "可以共享卷 [D1]。"
    bad.checks[1].quote_id = "S999"
    assert not rv.evaluate(bad)
    bad.checks[1].quote_id = "S1"
    bad.coverage[0].claim_ids.append("C9")
    assert not rv.evaluate(bad)


@pytest.mark.parametrize("question,alignment,expect,omit", [
    ("上线后侧栏各菜单项高度变了多少？", "series", "同一视口", "采样时间"),
    ("输出中哪些行重复填充后被截断，少几字节？", "none", "实际输出字节数", "内容相同"),
])
def test_comparison_context_overrides_indirect_alignment(question, alignment, expect, omit):
    plan = planner(intent="missing", missing_evidence=["结果快照"], alignment=alignment,
                   evidence_requirements=["变化前高度", "变化后高度"]).checked(question)
    assert expect in str(plan) and omit not in str(plan)


@pytest.mark.parametrize("title,source,text", [
    ("Windows make", "创建目录。 默认情况下启用的命令扩展允许您创建子目录。",
     "make 可创建目录，默认启用的命令扩展允许创建子目录"),
    ("Windows attr", "{+\\|-}a 设置 （ + ） 或清除 （ - ） 存档属性。", "attr 用 a 表示存档属性，+a 设置、-a 清除"),
    ("SQL Server FOO", "The FOO function requires at least three arguments, and no more than 10 arguments.",
     "FOO 至少需要 3 个参数，少于三个会报错"),
    ("SQL Server FOO", "mode\n\nWhen mode is omitted or has a value of 0 (default), the result is rounded.",
     '{"subject":"mode","relation":"default_value","value":0,"evidence":"D1.1"}'),
])
async def test_recover_variants_without_assuming_extra_consequences(title, source, text):
    r = render([source], title=title)
    rv, _ = r.prepare((text if text.startswith("{") else text + " [D1.1]") + "\nEND")
    assert rv.bound and text not in await r._fallback(rv)
    if title.startswith("SQL"):
        assert rv.packet["claims"][0]["text"].startswith("原文写道")
        assert "会报错" not in str(rv.packet)


def test_version_and_function_are_checked_independently_of_word_order():
    r = render(["function find_ids ( array $a ): array\n\n",
                "更新日志\n\n版本 说明 3.4.0 允许省略参数，之前版本必须传参。\n\n示例\n\n示例 3.3.0"],
               title="PHP find_ids")
    for fn, ok in [("find_ids", True), ("other_ids", False)]:
        rv, _ = r.prepare(f"自 PHP 3.4.0 起允许省略参数 {fn}，之前版本必须传参 [D2.1]\nEND")
        assert bool(rv.bound) == ok


@pytest.mark.parametrize("prefix,ok", [
    ("make 用于", True), ("make 命令可以用来", True), ("make 不能", False), ("delete 用于", False),
])
async def test_only_present_direct_purpose_sentence_if_default_cannot_be_verified(prefix, ok):
    r = render(["创建目录或子目录。 默认情况下启用的命令扩展允许您创建中间目录。"], title="Windows make")
    rv, _ = r.prepare(prefix + "创建目录或子目录，默认启用的命令扩展允许创建中间目录 [D1.1]\nEND")
    assert bool(rv.bound) == ok
    if ok:
        assert rv.packet["claims"][0]["text"] == "原文写道“创建目录或子目录。”"
        assert "创建目录" not in await r._fallback(rv)
