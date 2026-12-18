"""Bounded, evidence-only clarification for parent retrieval."""

import re

# The model chooses a relation, never the text of the added constraints.
ALIGNMENT = {
    "frame": ("同一帧", "同一坐标系", "坐标单位"),
    "viewport": ("同一视口下同一元素的测量值",),
    "series": ("采样时间范围", "按时刻配对的读数及单位"),
    "mapping": ("变更前后脱敏标识的实际对应关系",),
    "conversion": ("行列位置", "原始值", "转换后的值及类型"),
    "selection": ("各对象的脱敏标识及实际状态",),
    "overlap": ("各候选元素及祖先的布局、计算样式和层叠关系",),
}

_DERIVED = re.compile(
    r"(?:两者|二者|前后|两次.+|.+(?:与|和|前后).+)?的?(?:差值|差额|差距|差异字符数)(?:计算结果)?"
    r"|(?:最终|计算|推断)?结论|根本原因|计算结果|.+[（(]按.+去重计数[）)]"
)
_SUBSET_COUNT = re.compile(
    r"(?:已|实际)?(?:应用|选中|命中|受影响|符合).{0,24}的(?:\w{0,10}数[量目]|(?:行|列|边|项|条|个|对象|记录)数)"
)
_OCCLUSION = re.compile(r"遮[挡住掉蔽]|盖住|重叠|occlu|overlap|obscur", re.I)


def _conditions(alignment, question, labels):
    if (alignment == "series" and re.search(r"两[份次组个]|各自|各次|分别|前后", question + labels)
            and re.search(r"总数|次数|行数|数量|耗时|时长|总计|个数|清单|长度|校验和|世界坐标|帧序号", labels)
            and not re.search(r"各时刻|每[秒分时天]|逐[秒分时天]|随时间|时间序列|采样|峰值|趋势", question + labels)):
        return
    # A CSS rule overriding another is not a spatial overlap.
    if alignment == "overlap" and not _OCCLUSION.search(question) and re.search(
        r"规则|优先级|specificity|cascade", labels, re.I
    ):
        return
    if alignment == "series" and re.search(r"页面|网页|视口|viewport", question, re.I) and re.search(
        r"(?:宽度|高度|尺寸|width|height)", labels, re.I
    ) and re.search(r"前后|改版|before and after", question, re.I):
        alignment = "viewport"
    if alignment == "viewport" and re.search(r"同一?视口|same viewport", labels, re.I):
        return

    if alignment == "frame" and _OCCLUSION.search(question):
        yield "双方的实际边界及定位依据"
    for item in ALIGNMENT.get(alignment, ()):
        if item == "同一帧" and "同帧" in labels:
            continue
        if item == "行列位置" and "行号" in labels and "列名" in labels:
            continue
        if item not in labels:
            yield item


def _counterparts(question, labels):
    """Only complete a related request. Never copy raw question text into the reply."""
    if (re.search(r"最[先早后]|第一[个批次组条份帧]|末次|首次|先后|\b(?:first|last|earliest|latest)\b", question, re.I)
            and re.search(r"成功|失败|建[成立]|处理|执行|触发|写入|完成|发生|出现|操作|事件|记录", question)
            and not re.search(r"顺序|序号|时序|时间戳|时间先后|按时间|发生时间|操作时间|执行时间", labels)):
        yield "各次操作的实际顺序或时间戳"
    if (re.search(r"越界|out of (?:bounds|range)", question, re.I)
            and re.search(r"索引|下标|\bindex\b", labels, re.I)
            and not re.search(r"长度|\blength\b", labels, re.I)
            and not re.search(r"(?:长度|length)\s*(?:是|为|is|[=:：])?\s*\d", question, re.I)):
        yield "访问时的序列长度"
    if (re.search(r"并发|竞态|concurrent|race condition", question, re.I)
            and re.search(r"线程|thread", labels, re.I) and not re.search(r"读写|调用时序|调用记录", labels)):
        yield "同一对象上各线程的调用与读写时序"


def _required_records(question, records, fields):
    """Replace requests for inferred subsets with the observations needed to select them."""
    labels = "、".join(records + fields)
    # Do not request customer data for a binary outcome.
    if "拼接" in question and re.search("空串|空字符串", question):
        return ["该批次逐行拼接结果摘要"], ["完整行范围和脱敏行标识", "各行的空串标记"]
    if re.search("送达|投递", question) and re.search("未|没|漏|哪些", question):
        return ["对应批次发送明细和送达回执"], ["各条脱敏标识", "实际发送与送达状态"]
    if re.search("未绑定|没绑定|尚未绑定", question):
        fields = [s for s in fields if not re.search("未绑定|没绑定", s)]
        records = [s for s in records if not re.search("未绑定|没绑定", s)]
        if not re.search("名称|编号|标识", "、".join(records + fields)):
            fields.append("该时点全部对象的脱敏标识")
        if not any("绑定状态" in s for s in fields):
            fields.append("逐项绑定状态")
        if re.search("容量|大小", question) and not any("容量" in s for s in fields):
            fields.append("每项请求容量")
    if "截断" in question and "行" in question and "字节" in question:
        return ["本次处理各行的长度记录"], ["各行脱敏标识", "截断前字节数", "实际输出字节数"]
    if re.search("重复(?!填充|执行|运行|调用|发送)", question) and "行" in question and re.search("输出|结果|文本", labels + question):
        return ["该次输出的逐行记录"], ["各行行号", "可判断内容相同的脱敏标识"]
    if re.search("栈(?:顶|最上|顶部)", question) and "目录" in question:
        return ["操作完成时的目录状态快照"], ["栈顶路径", "实际工作目录"]
    if re.search("每台|节点|机器", question) and re.search("实际跑|实际运行|跑了", question):
        return ["该批任务的实际运行记录"], ["任务脱敏标识", "实际执行节点标识"]
    if "导出" in question and re.search("漏|少了", question) and "文件" in question:
        return ["导出时的完整目录快照", "该次导出清单"], ["两份记录中的脱敏文件相对路径"]
    if re.search("编号|标识", question) and re.search("变了|改变|变化|变成|重新编号", question):
        if "稳定" not in labels:
            fields.append("前后可关联且不随编号改变的稳定标识")
    if re.search("重启|重载", question) and re.search("丢|消失|缺少", question):
        if "文件" in question:
            for stage in ("重启前", "重启后"):
                if not re.search(stage + r".{0,8}文件", labels):
                    fields.append(stage + "文件路径清单")
    if re.search("旧版|老版", question) and re.search("切换|升级|变更", question):
        if not re.search("目标版本|新旧版本|新版本号", labels) and not re.search(
            r"(?:目标版本|新版本|切换到|升级到)\s*(?:号|是|为|[=:：])?\s*[vV]?\d", question
        ):
            fields.append("切换的目标版本")
    if "编码" in question and re.search("转换|转成|大小写|大写|小写", question) and re.search("相同|一样|重复", question):
        return ["编码转换记录"], ["逐项对应的原始和转换后编码的脱敏标识（保留相等关系）"]
    return records, list(dict.fromkeys(fields))


def _derived(label):
    if re.search(r"读数|传感器|计数器|记录中|上报|实测|返回值", label):
        return False
    return bool(_DERIVED.fullmatch(label))


def observations(plan, alignment, question):
    """Keep only safe raw observations and the conditions needed to relate them."""
    records = [s for s in plan["missing_evidence"] if not _derived(s)]
    covered = set(records)
    for record in records:
        for group in re.findall(r"[（(](?:包含|含)?([^（）()]+)[）)]", record):
            covered.update(label.strip() for label in re.split("[、，,]", group))
    fields = [s for s in plan["missing_fields"] if s not in covered and not _derived(s)]
    records, fields = _required_records(question, records, fields)
    if (alignment in {"none", "series"} and not re.search("随时间|每[秒分时天]|采样|时间序列", question)
            and re.search("菜单|按钮|页面|视口|侧栏|卡片", question)
            and re.search("宽度|高度|变宽|变窄|尺寸", question) and re.search("前后|变|最多|相比|差了", question)):
        alignment = "viewport"
    if re.search(r"多少|哪些|几[个条项]", question):
        for i, field in enumerate(fields):
            if _SUBSET_COUNT.fullmatch(field):
                subject = re.sub(r"数[量目]?$", "", field)
                fields[i] = subject + "的脱敏标识及实际状态"
                if alignment == "selection":
                    alignment = "none"

    labels = "、".join(records + fields)
    if re.search(r"重复|duplicate", question, re.I) and not re.search(r"逐次|每次|事件标识|时间戳", labels):
        for i, field in enumerate(fields):
            if re.search(r"(?:次数|\bcount)$", field, re.I):
                fields[i] += "或可按对象关联的逐次事件记录"
                break
    fields.extend(_conditions(alignment, question, labels))
    fields.extend(_counterparts(question, labels))
    return {**plan, "missing_evidence": records, "missing_fields": fields}
