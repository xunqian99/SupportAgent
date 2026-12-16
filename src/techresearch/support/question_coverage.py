"""Find unanswered parts of a manual question from visible lines and delivered definitions."""

import re
from collections import defaultdict
from dataclasses import dataclass

from . import answer_balance, fact_relations
from .passages import passage_span
from .semantic_evidence import Fact, Verdict, assignments, facts, sections


@dataclass(frozen=True)
class Definition:
    key: str
    first: int
    last: int
    facts: tuple[Fact, ...]

    def item(self, text):
        if self.first == self.last:
            return [self.key, self.first, text]
        return [self.key, self.first, self.last, text]


def definitions(entries, delivered, subjects):
    """Only read ranges that can be cited. Never join hits, versions or nonadjacent passages."""
    for key, packet in delivered.items():
        entry = entries.get(key)
        if not entry or entry["kind"] != "document":
            continue
        passages = packet["citation"].get("passages", {})
        for first in range(1, len(passages) + 1):
            head = passages.get(f"{key}.{first}", "")
            headings = {name for name, _ in sections(head) if name in subjects}
            if not headings:
                continue
            for last in (first + 1, first):
                span = passage_span(entry, packet, first, last, grouped=True)
                if not span:
                    continue
                quote = entry["citation"]["quote"][slice(*span)]
                for subject, body in sections(quote):
                    if subject in headings:
                        yield Definition(key, first, last, tuple(facts(subject, body)))
                break


def _covered(visible, witnesses, available):
    owners = defaultdict(set)
    for fact, sources in available.items():
        for source in sources:
            owners[source.key].add(fact.subject)
    for line in visible.splitlines():
        text = re.sub(r" \[D\d+\]", "", line)
        for fact in fact_relations.relations(text):
            yield fact.subject, fact.relation
        # A later line may describe the same property without repeating its
        # name. Only associate it with an unambiguous cited definition.
        subjects = {s for key, _ in witnesses.get(line, ()) for s in owners[key]}
        if len(subjects) != 1:
            continue
        subject = subjects.pop()
        if re.search("常驻内存|驻留内存|内存用量", text):
            yield subject, "threshold"
        if re.search("默认|缺省", text) and re.search("未压缩|不压缩|压缩配置", text):
            yield subject, "default"


_SETTING_EXAMPLE = re.compile(
    r"\b(?:via|through|using|with) (?:the )?([a-z][a-z0-9_]+) (?:setting|option)\s*:\s*"
    r"(?:[a-zA-Z0-9_]+\.)*\1\s*=\s*\{\s*['\"]([a-z][a-z0-9_]{1,63})['\"]\s*:"
    r"\s*(?:\d{1,12}|True|False|None)\s*\}",
    re.I,
)


_PUBLIC_EXAMPLE = re.compile(
    r"(?:\b(?:via|through|using|with) |(?:^|\n)Use )(?:the )?([a-z][a-z0-9_]+) "
    r"(?:setting|option)\s*:\s*(?:[a-zA-Z0-9_]+\.)*\1\s*=\s*"
    r"\{\s*['\"]([a-z][a-z0-9_]{1,63})['\"]\s*:\s*"
    r"(?:\d{1,12}|True|False|None|'[a-z][a-z_-]{0,19}'|\"[a-z][a-z_-]{0,19}\")"
    r"\s*\}[ \t]*(?:#[^\r\n]*)?\r?$",
    re.I | re.M,
)
_PRIVATE = re.compile(r"password|token|secret|credential|private|api_key|auth|access_key", re.I)


def _setting_keys(question, entries, delivered, visible, *, intent):
    """Tie a dictionary key to the named public setting, never publish a literal."""
    if not re.search(r"配置|入口|设置|参数|选项|键名", question):
        return
    candidates = {}
    for key, packet in delivered.items():
        entry = entries.get(key)
        if not entry or entry["kind"] != "document" or f"[{key}]" not in visible:
            continue
        parts = packet["citation"].get("passages", {})
        for first in range(1, len(parts) + 1):
            for last in (first, first + 1):
                span = passage_span(entry, packet, first, last, grouped=True)
                if not span:
                    continue
                quote = entry["citation"]["quote"][slice(*span)]
                example = (_PUBLIC_EXAMPLE if intent else _SETTING_EXAMPLE).search(quote)
                if not example or (intent and _PRIVATE.search(example[0])):
                    continue
                setting, option = example.groups()
                words = option.replace("_", " ")
                prefix = entry["citation"]["quote"][: span[0] + example.start()]
                headings = re.findall(r"(?m)^([^\r\n]+) [¶#][ \t]*\r?$", prefix)
                if (
                    not any(
                        f"[{key}]" in line
                        and re.search(
                            rf"(?<![A-Za-z0-9_]){re.escape(setting)}(?![A-Za-z0-9_])", line
                        )
                        for line in visible.splitlines()
                    )
                    or option in visible
                    or not headings
                    or headings[-1].casefold() != words.casefold()
                    or not re.search(
                        rf"(?<![A-Za-z0-9_])(?:{re.escape(words)}|{re.escape(option)})(?![A-Za-z0-9_])",
                        question,
                        re.I,
                    )
                    or _PRIVATE.search(setting + option)
                ):
                    continue
                candidates.setdefault((setting, option), Definition(key, first, last, ()))
                break
    if len(candidates) == 1:
        (setting, option), source = next(iter(candidates.items()))
        yield source.item(f"手册示例在 {setting} 中使用的键名为 {option}")


def missing_facts(
    question, entries, delivered, visible, *, witnesses=None, sections=False, intent=False
):
    if sections:
        yield from _setting_keys(question, entries, delivered, visible, intent=intent)
    defaults = bool(re.search("默认|缺省", question))
    thresholds = bool(re.search("分别|根据|单位|上限|阈值|限制|轮换", question))
    if witnesses is not None:
        defaults |= bool(
            re.search("留空|省略|(?:未|不|没)(?:有)?(?:设|指定|填|配|传|改|动)", question)
        )
        thresholds |= bool(re.search("比较|区别|差异|替换|封顶|更换|上界", question))
    if not defaults and not thresholds:
        return
    subjects = dict.fromkeys(re.findall(r"[A-Za-z][A-Za-z0-9_]+", question))
    available = defaultdict(list)
    for definition in definitions(entries, delivered, subjects):
        for fact in definition.facts:
            available[fact].append(definition)
    shown = set(assignments(re.sub(r" \[D\d+\]", "", visible)))
    covered = set(_covered(visible, witnesses, available)) if witnesses is not None else set()
    for fact, sources in available.items():
        if (fact.subject, fact.relation) in covered:
            continue
        if fact.check(available) is not Verdict.SUPPORTED:
            continue
        subject = fact.subject
        if fact.relation == "default" and defaults and fact not in shown:
            value = {"none": "None", "true": "True", "false": "False", "no limit": "无上限"}.get(
                fact.value, fact.value
            )
            text = f"{subject} 的默认值为 {value}"
            # A null marker on its own does not define the effective behavior.
            for source in sources:
                for mode in source.facts:
                    if (
                        mode.relation == "compression"
                        and mode.check(available) is Verdict.SUPPORTED
                    ):
                        action = "未压缩" if mode.value == "uncompressed" else "压缩"
                        yield source.item(f"{text}，默认发送{action}消息")
                        break
                else:
                    continue
                break
            else:
                yield sources[-1].item(text)
        if (
            fact.relation == "threshold"
            and thresholds
            and not any(
                subject in line and "内存" in line and re.search("常驻|驻留|用量", line)
                for line in visible.splitlines()
            )
        ):
            yield sources[-1].item(f"{subject} 按{fact.value}，超过上限后更换进程")


@dataclass(frozen=True)
class Comparison:
    intent: tuple[str, ...]
    required: tuple[str, ...]
    check: str

    def missing(self, question, visible):
        return all(re.search(pattern, question, re.I) for pattern in self.intent) and not all(
            re.search(pattern, visible, re.I) for pattern in self.required
        )


_COMPARISONS = (
    Comparison(
        ("队列|路由|routing_key", "两端|发送端|生产者|发布端|消费端"),
        ("交换机|exchange", "绑定|routing_key|路由键", "订阅|消费队列"),
        "发送端的目标队列、交换机和路由键与消费端实际订阅的队列及绑定关系是否一致",
    ),
    Comparison(
        ("连接|监听", "端口|port|listen_addresses", "对照|排查|比对|远程"),
        ("客户端.{0,20}(?:目标|地址|主机)", "端口|port"),
        "客户端连接目标的主机、解析地址和端口是否与服务端实际监听的地址及端口一致",
    ),
    Comparison(
        ("慢|延迟|时延|耗时", "归因|造成|导致|引起|责任", "操作|变更|发布|部署"),
        ("样本|耗时记录", "操作记录|变更记录|审计日志"),
        "同一环境和时段的慢请求原始耗时样本、操作记录与变更时间线，若有变更再对比前后耗时",
    ),
)


def missing_check(question, visible):
    return next((item.check for item in _COMPARISONS if item.missing(question, visible)), None)


def measurement_check(question, visible, *, intent=False):
    """Recommend the missing measurement, without inferring an observed result."""
    if not re.search("无法|不能|不足以|未能|尚无|缺少", visible):
        return None
    rate = re.search(r"吞吐|速率|[qt]ps\b", question, re.I) or (
        re.search("每(?:秒|分钟|小时|天)", question)
        and re.search("多少|几次|多大|数量|总数|次数|条数|速率", question)
    )
    if intent:
        windowed_count = re.search(
            r"(?:每|一)(?:秒|分钟|小时|天|日)[^，。？！]{0,15}(?:多少|几(?!点|时|分|秒)|数量|总数|次数|条数)",
            question,
        )
        rate = re.search(r"吞吐|速率|[qt]ps\b", question, re.I) or (
            windowed_count and not re.search("调度|定时|周期|维护|耗时|延迟|时延|多久", question)
        )
    if rate and not re.search("增量|计数差|单位时间|速率指标", visible):
        return "同一实例和统计范围内两个采样时点的累计计数，排除计数重置后用差值除以时间间隔"
    if (
        re.search("重复|多次|重放|重入", question)
        and re.search("重试|重发|发送|投递|请求|执行|幂等", question)
        and not ("幂等" in visible and re.search("成功次数|成功记录", visible))
    ):
        return "同一业务标识下的各次处理和幂等记录，逐笔比对实际业务流水，统计成功次数"
    return None


def guided_check(question, hints, visible):
    """A brief can disambiguate a topic, never supply text or assert a fact."""
    if re.search(r"(?<![A-Za-z0-9_])p\d{1,2}(?:\.\d+)?(?!\d)|百分位", question, re.I):
        return answer_balance.extra_check("分位", visible)
    context = "\n".join([*hints.get("checks", []), hints.get("boundary", "")])
    for comparison in _COMPARISONS:
        if any(re.search(term, question, re.I) for term in comparison.intent):
            if comparison.missing(question + "\n" + context, visible):
                return comparison.check
    return None


def assumes_record(text):
    return bool(
        re.search(
            r"(?:这份|该|上述|本次)(?:失败|异常|超时|缺失)(?:的)?(?:归档|日志|记录|样本)", text
        )
    )


def check_terms(check, question):
    """A user-named event may describe automation, not a new automatic operation."""
    return re.sub(r"自动[\u4e00-\u9fff]{2}",lambda m: m[0][2:] if m[0] in question else m[0],check)


def check_method(text, *, steps=False):
    """A request to label incomplete rows doesn't assert a result."""
    if steps:
        text = re.sub(
            r"(确认|核实|检查)((?:观察|采样|统计|监测)(?:期限?|时长|窗口|时间窗))已满",
            r"\1\2是否已满", text,
        )
    return re.sub(r"(?:并说明|另说明|单独说明|单列说明)(?=[，。]|$)", "并单列", text)


def filter_method(text, *, aggregate=False):
    """Classify predicates in a requested aggregation, leaving any live assertion blocked."""
    if not text.startswith("核对") or not re.search(r"分组|去重|排序|分子|分母|求和|汇总", text):
        return text
    if aggregate:
        text = re.sub(
            r"((?:只取|筛选|选取|保留|仅取|统计|选出)[^，,。；;]{0,12})已完成的(?=[\u4e00-\u9fff])",
            r"\1完成状态的", text,
        )
    text = re.sub(r"筛(?:选)?已完成(?=且|的)", "筛选完成状态", text)
    text = re.sub(r"(汇总[^，。]{0,12})已完成的",r"\1完成的",text)
    return re.sub(
        r"([，,])其(?=中[^，。]{1,24}为分[子母]|[^，。]{1,24}(?:计入|去重|为分[子母]))",
        r"\1按该", text,
    )


def _observation_intent(question):
    """Normalize the intent for routing only. Preserve quantities and independent manual requests."""
    question = re.sub(r"(?:单|仅|只|光)(?:依靠|根据|依据|凭借|凭|靠|看|用|有|读)", "仅凭", question)
    question = re.sub(r"昨[天日]?(?:上午|下午|晚上|夜里)|昨夜|前晚|本月|本季度|过去一周|上个?月|这几天", "昨天", question)
    question = re.sub(
        r"中位(?!数)|均值|累计值|差值|变化量|次数|件数|人数|总额|分布|增幅|增量|"
        r"(?<!\w)P\d{1,2}(?:\.\d+)?(?!\d)",
        "多少", question, flags=re.I,
    )
    return question


_PERIOD = re.compile(
    r"(?:最近|近|过去|此前|之前|过去的|最近的)(?:[一二两三四五六七八九十几]+|\d{1,3})个?"
    r"(?:分钟|小时|天|日|周|星期|月|季度|年)"
)


def operational_gap(question, *, contextual=False, expanded=False, precise=False, plan=False,
                    statistics=False, groups=False, outcomes=False, metrics=False, steps=False, totals=False,
                    aggregate=False):
    """A question about actual measurements with explicitly missing observations."""
    if steps:
        question = _PERIOD.sub("上周", question)
    if aggregate:
        question = re.sub(r"是什么时(?:间|刻|候)|什么时刻", "何时", question)
        question = re.sub(r"本月|上个季度|本季度|上季度|本年度|今年|去年", "上月", question)
    if totals:
        question = re.sub("总量|合计|总和|总额|次数|累计量|汇总值|总金额", "总数", question)
    if metrics:
        question = _observation_intent(question)
    if outcomes:
        question = re.sub(r"前天|前日|前一周|上个星期|近几日|前一日", "昨天",question)
        question = re.sub(r"指出|找出|筛出|报出", "列出",question)
    if precise:
        question = re.sub(r"(?:只|仅)(?:拿到|收到|提供了?|看过|给了?|能看到|参考|依据)", "只有", question)
    if groups:
        question = re.sub(r"分别(?=有|多少|是?几[条次个台笔]|占比|收|发|完成|执行)", "各自",question)
    if not re.search(
        r"(?:仅凭|只凭|光靠|只靠|只给|只有|只看|仅有|仅根据|单靠).{0,28}"
        r"(?:手册|指南|文档|说明|教程|配置|资料)|只知道|仅知道|"
        r"(?:没有|缺少|未提供|没提供|没给|无任何).{0,12}(?:样本|采样|数据|日志|记录|监控|观测)",
        question,
    ):
        return ""
    if re.search(
        r"默认|定义|语义|含义|介绍|解释|作用|代表什么|是什么|如何设置|怎么配置|原理|"
        r"分别|有何区别|有什么区别|写了什么|说明.{0,10}(?:行为|机制|用法)|"
        r"(?:如何|怎么|怎样)(?:启用|开启|使用|安装|关闭|设置|配置)|(?:统计|包含)的?是?哪些|"
        r"[0-9]+\s*(?:次|条|笔|件|%|个|台|张|页|元|份)",
        question,
    ):
        return ""
    if not re.search(
        r"当前|实际|现场|这台|这周|本周|今[早天日晨]|昨天|昨日|昨晚|上周|上月|今晚|明天|现在|生产环境",
        re.sub(r"过去(?:一|两|几)?(?:周|月|天)", "上周", question) if expanded else question,
    ):
        return ""
    if plan:
        if statistics and re.search(r"中位数|百分位|分位数|最[长短慢快大小多高低少]|[多少几]次|总时长",question):
            return "仅凭现有资料无法确定所问时段的实际结果，还缺少对应的原始记录"
        if re.search(r"哪些|哪[台个批种几家]|清单|名单|编号|排名|列出|谁|几[笔次个]|多少|"
                     r"总数|数量|率|占比|比例|平均|峰值|实际|现场|最长|最短|分位|耗时",question):
            return "仅凭现有资料无法确定所问时段的实际结果，还缺少对应的原始记录"
        return ""
    if precise and re.search(r"率|比例|均值|平均|总耗时|耗时分布|时长分布", question):
        return "无法仅凭现有资料确定所问时段的实际统计值"
    if re.search(r"(?:编号|清单|名单)", question) and re.search(r"数量|总数|多少", question):
        return "无法仅凭现有资料确认具体清单和实际数量"
    if re.search(
        r"多少|几[个次条笔份台]|数值|峰值|总量|总数|数量|比率|命中率|占比|分位数", question
    ) or (contextual and re.search(r"实际[^，。？\n]{1,16}[量率值数](?=吗|呢|[？?]|$)", question)):
        return "无法仅凭现有资料确定所问范围内的实际数值"
    if re.search(r"哪些|哪一[个笔条]|清单|名单|编号", question) or (
        expanded and re.search(r"列出|哪[台批个类套组种家]|哪个|谁|最长|最短|排名",question)
    ):
        return "无法仅凭现有资料确定该时段涉及的具体对象"
    return ""


_OBSERVABLE = re.compile(
    r"多少|哪些|哪一[个笔条]|几[个次条笔份台]|清单|名单|编号|占比|[量率值数](?=吗|呢|有|是|$)"
)
_INQUIRY = re.compile(r"请|如何|怎么|怎样|是否|给出|列出|帮我|告诉|需要|我想|我要")
_CHECK_METHOD = re.compile(
    r"核|复查|查证|检查|验证|比对|补证|取证|证明|取数|采样|记录|证据|材料|怎么查"
)


_FOLLOWUP = re.compile(
    r"(?:那|还|请|要|该|应该|又|我)?(?:如何|怎么|怎样)(?:来)?(?:确认|判定|查明|核实|查清)(?:呢|吗)?"
    r"|(?:可以|能|能否)?(?:直接)?(?:给出|告诉我|告知我)(?:结果|答案)?(?:呢|吗)?"
)


def _measurement_only(question, *, followups=False):
    """Every independent request must be about the measurement or how to check it."""
    for clause in re.split(r"[，,。！？!?\n；;]|(?:另外|顺便|以及|(?=(?:还|并|同时)请))", question):
        clause = clause.strip()
        if followups and _FOLLOWUP.fullmatch(clause):
            continue
        if _INQUIRY.search(clause) and not (
            _OBSERVABLE.search(clause) or _CHECK_METHOD.search(clause)
        ):
            return False
    return True


def needs_observations(state, *, followups=False, expanded=False, precise=False, plan=False,
                       statistics=False, groups=False, outcomes=False, metrics=False, steps=False, totals=False,
                       aggregate=False):
    """A restrictive answer is appropriate only for a standalone measurement request."""
    question = state["question"]
    if state.get("confirmed_context") or state.get("provided_evidence") is not None:
        return False
    messages = state.get("messages") or []
    if messages and not (
        len(messages) == 1
        and messages[0].get("role") == "user"
        and messages[0].get("content") == question
    ):
        return False
    inquiry = question
    if steps and re.search(
        r"(?:哪些|哪种|哪个|什么).{0,6}(?:参数|选项|开关|命令|接口)(?:能|可以|可|用来)|"
        r"(?:另[外请]?|顺便|也请|同时|并请|还请)(?:告诉我|请)?(?:解释|说明|提供|介绍|给出|描述)"
        r".{0,16}(?:步骤|用法|接口|选项|行为|命令|配置|设置|参数|操作|原因|原理|方式)", question,
    ):
        return False
    if expanded and re.search(r"(?:超过|超出|大于|长于|少于|低于)[零一二两三四五六七八九十百千\d]+(?:毫秒|秒|分钟|小时|天)", question):
        inquiry = re.sub(r"列出", "哪些", question)
    if precise:
        inquiry = re.sub(r"排查|核验|复核|查证|调查|确认|取证", "验证", inquiry)
    if plan:
        inquiry = re.sub(r"(?<=[，,。！？!?；;])(?:应该|应|要|具体|又|该)?(?:怎么|如何|怎样)(?:算|计算|统计|筛选|比较)(?:呢)?(?=$|[，,。！？!?；;])", "验证", inquiry)
        inquiry = re.sub(r"需要.{0,5}(?:信息|明细|数据)|哪几个|哪几台|哪家|哪台|哪种", "哪些", inquiry)
    if statistics:
        inquiry = inquiry.replace("申请", "申办")
        inquiry = re.sub(r"(?:中位数|百分位|分位数|最长|最短|最多|最少)", "多少", inquiry)
    if groups:
        inquiry = inquiry.replace("请求", "调用")
        inquiry = re.sub(r"(?:哪[批家台个种]|比例|最大|最高|最低|数量|排名)", "多少", inquiry)
    if metrics:
        inquiry = _observation_intent(inquiry)
        inquiry = re.sub(
            r"(?<![^，。！？!?；;\n])(?:我|要|该|应该|具体|可以|还|能){0,3}(?:如何|怎么|怎样)(?:来)?"
            r"(?:查|测|测量|查验|计算|核算|确认|判断|验证|核实|核对|复核|统计|查证)(?:呢)?"
            r"(?=$|[，。！？!?；;\n])", "验证", inquiry,
        )
    if not operational_gap(question, contextual=True, expanded=expanded, precise=precise,
                           plan=plan, statistics=statistics, groups=groups, outcomes=outcomes,
                           metrics=metrics, steps=steps, totals=totals, aggregate=aggregate) or not _measurement_only(
        inquiry, followups=followups
    ):
        return False
    # A version or a date is not a reading. Otherwise keep the full answer
    # path even if a supplied quantity has an unfamiliar unit or none at all.
    content = re.sub(
        r"(?i)\bv?\d+(?:\.\d+){2,}\b|\d+\s*(?:年|月|日|号|点)|"
        r"\d{1,2}:\d{2}(?::\d{2})?|[a-z_][a-z0-9_]*",
        " ",
        question,
    )
    if expanded:
        content = re.sub(r"(?:超过|超出|大于|长于|少于|低于)[零一二两三四五六七八九十百千\d]+(?:毫秒|秒|分钟|小时|天)", "阈值", content)
    if steps:
        content = _PERIOD.sub("时段", content)
    if re.search(r"\d|[零〇一二两三四五六七八九十百千万亿]{2,}", content):
        return False
    # Preserve a second, answerable request regardless of its position.
    if aggregate:
        question = re.sub(r"是什么时(?:间|刻|候)", "何时", question)
    if re.search(
        r"哪[里儿]|在哪|入口|用法|有什么|是什么|为什么|为何|列出(?:可选|支持)|"
        r"(?:如何|怎么|怎样)(?:改|开|关|用|启|配|写|传|指定|选择)|"
        r"(?:具体|哪些|什么|哪个|可选)(?:参数|选项|字段|配置|方法)",
        question,
    ):
        return False
    return True


_RATE_OR_VALUE = re.compile(
    r"比率|频率|比例|占比|[量数]比|百分|率|每[秒分时天日周月]|平均|分位|峰值|最高|总额|金额|耗时|多久"
)
_COUNT = re.compile(r"几次|多少次|多少[个条份笔台件单]|次数|数量|条数|总数|个数")
_OBJECTS = re.compile(r"哪些|清单|名单|编号|多少[个条份笔台件单]|数量|条数|总数|个数")
_VERSION = re.compile(r"过期|旧版|旧值|旧数据|陈旧|未更新|版本(?:落后|不一致)")
_REPEATED = re.compile(r"重试|重发|重传|重投|重新提交|重新发送|再次尝试")
_TIMEOUT = re.compile(r"超时|未(?:获|收到)?确认|没(?:有)?收到确认|未应答|无响应")


def needs_count_guard(question):
    """Keep explicit safeguards where the requested count is easy to confuse with attempts."""
    return (
        (_VERSION.search(question) or _TIMEOUT.search(question) or _REPEATED.search(question))
        and (_COUNT.search(question) or re.search(r"清单|名单|编号", question))
        and not _RATE_OR_VALUE.search(question)
    )


def measurement_advice(question, *, occupancy=False, attempts=False, expanded=False, precise=False):
    """Checks for an explicitly unobserved outcome. Never infer a value or an event."""
    if precise and re.search(r"失败率|成功率|错误率|命中率|超时率|拒绝率", question):
        outcome = re.search(r"(失败|成功|错误|命中|超时|拒绝)率", question)[1]
        return (
            "核对同一环境和时间窗内每笔原始请求的标识与实际结果，区分重试尝试和最终结果，按所问口径去重",
            f"核对{outcome}请求数，除以同口径的总请求数，排除零分母并单列结果缺失的记录",
        )
    if precise and re.search(r"断开|中断|断连|断线|关闭",question) and re.search(
        r"主动|发起|哪一端|哪一方|对端|原因",question
    ):
        return (
            "核对同一环境和所问时段内两端的原始日志，按连接或会话标识配对双方的关闭事件，对齐时钟与时间戳",
            "核对双方记录的关闭原因、发起方与接收方，排除网络故障或超时后列出符合条件的对象，证据不足的单列",
        )
    if expanded and "平均" in question and re.search("耗时|时间|时长|多久", question):
        return (
            "核对同一时窗各对象的原始起止记录和标识，按相同口径汇总总耗时与调用次数，若用累计值则先检查重置并计算起止差值",
            "核对各组有效次数，排除零次和缺失的样本，用总耗时除以对应次数得到平均耗时，统一单位后比较并标记并列项",
        )
    if expanded and re.search("超过|超出|大于|长于|少于|低于", question) and re.search("毫秒|秒|分钟|小时|天",question):
        return (
            "核对所问环境和时段的原始事件明细，按同一对象和尝试标识配对所问的起止事件，确认记录完整并对齐时区和时钟",
            "核对每对终点减去起点的时间差，统一单位后按所问阈值及比较方向筛选，列出符合条件的标识并单列缺失记录",
        )
    if expanded and _REPEATED.search(question) and re.search("最终.*失败|仍.*失败", question):
        return (
            "核对所问时窗和环境的执行明细，按对象标识关联首次尝试、后续实际执行和最终结果，排除仅有安排的记录",
            "核对最后一次执行的失败终态及后续记录，排除尚未结束或随后成功的对象，按标识去重并单列记录不完整者",
        )
    if (
        occupancy
        and re.search(r"同时|并发|在用|占用", question)
        and re.search(r"使用|在用|占用|借出|租用", question)
        and re.search(r"峰值|最高|最大|最多", question)
        and not re.search(r"率|比例|占比|耗时|时长|允许|上限|容量|可用|空闲|平均|分位", question)
    ):
        return (
            "核对同一目标和时窗的在用数量时序记录，取采样最大值，采样间隙可能漏掉实际峰值",
            "核对期初在用数量和完整的占用、释放明细，按对象和时间重建同时在用数量，取窗口内峰值",
        )
    if _RATE_OR_VALUE.search(question):
        return None
    objects = _OBJECTS.search(question)
    if not objects and not _COUNT.search(question):
        return None
    if _VERSION.search(question) and re.search("读|返回|版本|使用|用过期|查询|缓存", question):
        return (
            "核对所问时段内每笔请求的对象标识、读取时点和实际返回的版本或内容，保留原始记录",
            "核对同一对象在读取时点已提交的有效版本和写入记录，逐笔比对返回值，证据齐全后汇总不符项并列明无法核实的请求",
        )
    if (
        objects and (action := _REPEATED.search(question))
        and re.search("成功|签收|完成|通过|送达|恢复", question[action.end():])
        and not re.search("未|没|不|失败|拒绝|丢失", question[action.end():])
    ):
        return (
            "核对所问时段内的原始操作记录和成功回执，按同一业务对象标识关联每次尝试的时间和结果",
            f"核对首次失败、后续{action[0]}和最终成功确认的完整顺序，按对象标识去重计数，单列缺少记录的对象",
        )
    if (attempts and _REPEATED.search(question)
        and not re.search("未|没有|成功|失败|拒绝|取消|超时|耗时|安排|计划|调度|终止|限制|用完", question)):
        count = (
            "按原对象标识去重，统计实际发生重复尝试的不同对象数"
            if objects else "按每次尝试标识去重，统计实际重复尝试的次数"
        )
        return (
            "核对目标环境和所问时间窗内的执行明细及覆盖范围，按同一对象标识关联首次操作和后续实际尝试",
            f"核对每次启动记录、尝试标识和时点，排除只有安排而没有实际执行的记录，{count}，单列无法确认的部分",
        )
    if (
        _TIMEOUT.search(question) and re.search("关闭|中止|断开|断连|失败|取消|终止", question)
        and not re.search("(?:未|没有|没|不)(?:被|能|会)?(?:关闭|中止|断开|断连|失败|取消|终止)", question)
    ):
        return (
            "核对目标实例在所问时段内的逐笔事件日志、对象标识、结束时间和原因，确认时区与记录覆盖范围",
            "核对同一对象的发送、应答和超时记录，按结束原因逐笔比对，排除重复日志后统计符合条件的次数，单列原因不明的事件",
        )
    return None
