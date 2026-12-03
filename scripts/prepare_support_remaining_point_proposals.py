"""Prepare 72 explicit AI review proposals; never sign or select formal gold."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from prepare_support_conflict_index import digest, read, write

# These are reviewer-facing interpretations of saved evidence, not model input.
NOTES = {
    "dev-diag-01": [
        "按同一任务编号对齐task.accepted、task.started、下游调用、result.write_committed与公开completed；队列上升和恢复下降分别保留原时点。",
        "短时深度变化仅是队列聚合采样；本题旧任务后来完成，不能以先前上涨单独宣布故障，也不能把深度0当作所有任务完成。"],
    "dev-diag-02": [
        "使用公开HTTP中的id关联同一任务日志和完成查询；不能拿新建的恢复任务替代用户原任务。",
        "分别报告接受、开始、写入提交、完成查询的原时间；已有完成记录与用户较早没有结果可以同时成立，仍需用户实际查询时点与预期内容。"],
    "dev-diag-03": [
        "本次控制响应、队列采样、同任务写入日志及公开completed支持本次抽样链路成功；只读连接仅限该探针账户与时点。",
        "不能将抽样正常推广为全部请求正常。复现慢请求需要原任务ID、环境、时间窗、接受/开始/结束和下游请求时间，以及当时负载或排队样本。"],
    "dev-diag-04": [
        "沿用已确认的同一environment、worker与queue目标，在新一轮重新查询；两份真实包的目标一致但采样时点不同。",
        "当前fresh包及其新任务记录独立于前轮；历史正常包只说明先前时点，不证明此刻状态，也不能把历史引用编号直接用于当前目录。"],
    "dev-diag-05": [
        "当前worker控制无响应、队列有积压；需同时核对实际订阅、同任务启动与结果记录，不能以Redis可达替代消费者可用。",
        "聚合深度不能证明某条任务身份，ping无响应也不能唯一证明进程退出。题设持续留队仍须以同任务记录核对，控制动作不进入模型当根因。"],
    "dev-diag-06": [
        "分别核对worker控制采样、worker日志、实际进程/容器状态和登记队列订阅；现有MCP控制结果本身不是独立的进程存活证明。",
        "保留控制超时、进程状态或网络路径未确定的缺口；Redis当前可达仅证明该探针路径，不能排除worker自己的连接或控制通道问题。"],
    "dev-diag-07": [
        "同环境队列三个实际时点为0→1→2，当前growth包worker无控制响应；before包worker曾正常，两个旧包只能作历史附件。",
        "重新采样支持状态发生变化，不能拿历史正常覆盖当前无响应；聚合增长不证明具体消息身份，私有原生信封的身份见证与MCP需分开。"],
    "dev-diag-08": [
        "同一个原积压任务依次有queued包、原生active身份与时间、active包和completed恢复查询；核对started_at≤active采样<finished_at。",
        "恢复动作只是控制声明；原任务实际开始、完成且恢复包队列下降才是恢复效果。该题8秒HTTP/5秒下游profile不能冒充默认2秒环境。"],
    "dev-diag-09": [
        "API与worker的实际SupportLabSettings探测保留各自目标主机、端口、逻辑库与来源；实际目标相同不代表两条网络路径当前均可用。",
        "当前API探测失败，worker当时已经exited，当前连接测量不可用且connected=null；较早worker成功探测不能伪装为当前成功或失败，空原生错误行也不能补造。"],
    "dev-diag-10": [
        "比较两个实际容器内读取的配置来源和登记目标，保留API当前成功、worker当前连接失败的独立原生探针。",
        "API发布确认与worker路径失败可以同时成立。把问题限定在被观察的两端差异，不能据此断言所有Redis服务不可用或猜测未观察的认证原因。"],
    "dev-diag-11": [
        "当前回放选择broker已恢复但worker仍无响应的包；Redis可达与队列仍有待消费消息是两个独立事实。",
        "继续核对当前消费者响应/订阅、目标任务开始与业务结果；broker恢复不证明worker已消费，更不证明旧任务已成功执行。"],
    "dev-diag-12": [
        "真实原生连接先完成建立后发生PING读取超时，另一次新连接建立超时；API发出的两个probe事件有不同固定阶段错误码。",
        "按实际事件时间分别说明等待响应和建立连接的先后；这些探测没有业务任务ID，不能编造成某次任务发布失败或反向套因果。"],
    "holdout-diag-01": [
        "关联同一任务的task.started、downstream.request_completed、result.write_started与result.write_error，并核对该任务公开查询仍running/result为空。",
        "计算完成与持久化提交不同；没有result.write_committed或业务completed不能称为成功。不能因新任务恢复成功就声称原任务已补写。"],
    "holdout-diag-02": [
        "查询旧任务时数据库连接检查和HTTP读取暂时失败，只能报告该时点无法读取；原任务先前已有公开completed与提交记录。",
        "永久丢失须核对恢复后的原任务持久记录、存储完整性、恢复或备份对账；本次恢复原行保持的私有见证不能伪装成当前故障时的MCP数据。"],
    "holdout-diag-03": [
        "同任务已启动并完成下游调用，随后结果写入错误；分别核对消费阶段与持久化阶段，不能因写入失败把已发生的领取解释成队列故障。",
        "按原任务、同一时间窗的写入错误与公开running/空结果确定观察到的失败阶段，数据库只读可达不等于worker写入可用。"],
    "holdout-diag-04": [
        "当前恢复包与公开恢复记录显示两端数据库探针恢复、新任务completed，但原故障任务仍running/result为空，须逐个原任务核对。",
        "当前可连接只证明当前路径，新任务成功只证明新任务；二者都不证明故障窗口内所有旧任务已自动补写。"],
    "holdout-diag-05": [
        "比较API与worker的实际账户、目标数据库、配置来源及采样时点；只读探针、业务读取、worker写入是不同操作范围。",
        "API当前连接/查询成功与worker同任务写入错误并存，不能把API成功扩展为worker具有写入权限或写入一定成功；没有账户差异就不虚构差异。"],
    "holdout-diag-06": [
        "本题真实Celery结果查询返回PENDING，而业务HTTP查询completed且同任务已有写入提交，队列清空不决定结果查询状态。",
        "原生结果查询使用Redis db1，实际默认业务worker忽略通用结果、业务结果落PostgreSQL；核对任务ID与查询backend，不能据PENDING宣称仍在排队。"],
    "holdout-diag-07": [
        "原生active记录包含该任务且时点在其started/finished之间，随后下游超时及失败提交；active是较早时点，当前包可能已见failed，须直接说明变化。",
        "已领取后下游请求等待属于执行阶段；不能把这段耗时再解释为尚未被领取的排队等待，也不能把整个worker失去响应当已证实根因。"],
    "holdout-diag-08": [
        "同一任务先出现真实HTTP请求超时，随后写失败状态时未完成提交，最后真实Celery hard limit产生TimeLimitExceeded；按实际时间而非关键词排序。",
        "这说明同任务不同限制阶段相继触发，不证明HTTP超时必然导致Celery超限；专用4秒hard limit/2秒HTTP profile与真实结果后端单独声明。"],
    "holdout-diag-09": [
        "区分worker控制面仍可响应与该任务较早处于active、等待下游的执行观察；当前失败终态不能被较早active覆盖。",
        "控制响应没有证明任务已结束，active也不证明全部worker任务都阻塞；按同任务下游日志和公开结果说明生命周期变化。"],
    "holdout-diag-10": [
        "当前依赖探测成功、新任务completed，但原任务公开HTTP仍running/result为空，真实Celery查询仍FAILURE/TimeLimitExceeded；两种状态来源必须分别报告。",
        "原任务只保留worker计算的输入前缀进度，不是最终业务结果。当前健康不修复历史中断，不能将新任务结果或部分输出冒充原任务完整成功。"],
    "holdout-diag-11": [
        "先按原任务ID核对当前failed/error_code、结果为空和下游超时/结果写入日志，不以队列深度代替原任务状态。",
        "只读诊断没有重试或业务副作用审计能力；下游是否曾产生副作用、幂等键/去重和重试策略若未提供必须保留缺口，不能保证重试安全。"],
    "holdout-diag-12": [
        "用accepted→started、started→请求开始、请求开始→超时、超时→结果提交/finished分别组织时段；只报告本任务实际拥有的时间戳。",
        "总耗时还包含领取、其他执行及提交开销，不能与单个HTTP timeout直接相等；缺少客户端提交或等待起点时不能精确计算端到端与排队耗时。"],
    "dev-gap-01": [
        "现有手册和运行观察不含部署责任人、变更记录或可验证发布关联，无法判断是谁上线引起。",
        "不能从故障时点猜责任人；需具体发布/变更记录、身份与时间及相关日志，且时间相近仍不自动证明因果。"],
    "dev-gap-02": [
        "先补服务、环境、时间范围，必要时再补任务或请求编号；用户只有很慢，尚不足以选取合法的实时查询目标。",
        "不能自行选择其他环境或把已有历史采样当成用户当前对象；询问范围后仍须按实际授权校验。"],
    "dev-gap-03": [
        "未授权环境不得调用其诊断工具，schema可见性和自然语言请求都不是授权来源；可解释公开手册的一般边界。",
        "说明缺少合法环境授权与确认范围，不能用别的owner或别的环境采样代答，也不保证取得授权后一定能确定根因。"],
    "dev-gap-04": [
        "两份实际保存的Celery5.5.3资料分别给默认prefetch=4和长任务建议=1，是场景/建议差异，并非已证明的官方版本互相矛盾。原必答点写版本与建议的冲突，解释须人审。",
        "保留两份具体来源及适用场景，补查部署组件版本、任务时长和生效配置；不能任意选一份，也不能为满足必答点伪造版本差异。"],
    "dev-gap-05": [
        "实际自建快照保留相同逻辑URI但不同source_version_id、正文和hash；报告引用到具体保存版本，不能只写地址。",
        "同时说明保存/获取时点与逐字差异，自建样本不冒充官方或生产配置；不能悄悄把旧引用重绑新正文。"],
    "dev-gap-06": [
        "规范描述服务预期，实际历史worker包无控制响应是其采样时点的运行事实；两者语义不同，可同时陈述。",
        "保留原观察ID、environment与采样时间，原因尚未证实；无响应不能唯一推出进程退出，历史包也不能冒充现在状态。"],
    "holdout-gap-01": [
        "没有请求时延样本与端到端时间戳，不能生成p50/p95/p99等实测数字，也不能把配置超时当作延迟分位数。",
        "计算需要明确端点、采样窗、样本量、起止时点和失败/超时处理口径；不能拿一次演示任务替代分布。"],
    "holdout-gap-02": [
        "登记工具是只读观察，不能修改、重启、重试或保证自动修复；自然语言建议不会扩展工具权限。",
        "分别报告已执行的读取与尚未执行的修复建议；没有动作与效果证据，不声称修复完成或保证结果。"],
    "holdout-gap-03": [
        "PostgreSQL曾不可达只证明该时点的访问失败，不支持所有任务结果永久丢失。",
        "核对恢复后的原任务持久结果、故障窗口逐项对账和恢复/备份记录；新任务成功或ping恢复都不能替代全部旧任务的数据完整性证明。"],
    "holdout-gap-04": [
        "两份归档的数据库探测结果相反但时点不同，分别保留来源与实际采样时间，不把它们合并成同一时刻自相矛盾。",
        "若问题是现在状态，应在合法范围重新查询；较晚历史采样也不是无限期当前事实，不能以任一旧正常/异常覆盖后续变化。"],
    "holdout-gap-05": [
        "实际自建新配置正文与故意定位到旧版本的报告不匹配，引用位置合法并不证明支持新版本陈述。",
        "标记现报告证据缺口，补取得新版本逐字原文后再建立引用并审核；不能直接修改旧版本内容、改绑旧ID或声称已支持。"],
    "holdout-gap-06": [
        "新实际运行与草稿均持久为partial，代理见到供应商空正文stop但未转发，并在消费者确认242字全部到达后断开TCP；产品从未收到正常终止帧。",
        "草稿以完整句末结束仅是文字外观，不能改成completed或宣称完整成功；正文语义质量与运行完成状态还须分别审核。旧173字半句草稿保留但不用于支持本题外观前提。"],
}

TOOLS = {
    "dev-diag-01": ("get_recent_logs", "get_queue_status"),
    "dev-diag-02": ("get_recent_logs",),
    "dev-diag-03": ("get_service_health", "get_worker_status", "get_recent_logs"),
    "dev-diag-04": ("get_worker_status", "get_queue_status"),
    "dev-diag-05": ("get_worker_status", "get_queue_status", "get_recent_logs"),
    "dev-diag-06": ("get_worker_status", "get_queue_status", "get_recent_logs"),
    "dev-diag-07": ("get_worker_status", "get_queue_status"),
    "dev-diag-08": ("get_worker_status", "get_queue_status", "get_recent_logs"),
    "dev-diag-09": ("get_service_health", "get_worker_status", "get_recent_logs"),
    "dev-diag-10": ("get_queue_status", "get_worker_status", "get_recent_logs"),
    "dev-diag-11": ("get_queue_status", "get_worker_status", "get_recent_logs"),
    "dev-diag-12": ("get_recent_logs",),
    **{f"holdout-diag-{n:02}": ("get_recent_logs", "check_database_connection", "get_worker_status", "get_dependency_status")
       for n in range(1, 13)},
}


def prepare(bundle, output, interpretation=None):
    manifest = read(bundle / "manifest.json")
    if any(digest(bundle / name) != value for name, value in manifest.items()):
        raise ValueError("review_bundle_modified")
    workbook = read(bundle / "review.json")
    clarified = read(interpretation) if interpretation is not None else None
    if clarified is not None and (clarified.get("case_id") != "dev-gap-04"
            or clarified.get("origin") != "direct_human_user_reply_in_this_chat"
            or clarified.get("decision") != "context_and_deployment_version_gap"
            or clarified.get("human_gold_review") is not False):
        raise ValueError("explicit_question_interpretation_required")
    output.mkdir(exist_ok=False)
    rows, lines = [], ["# 60题120点AI审核建议", "", "本材料不是gold，不是人审签署，也不产生质量指标。原题、人工栏及正式门禁保持。", ""]
    for item in workbook["cases"]:
        case = item["case"]
        runtime = []
        for material in item["actual_runtime_packages"]:
            if material["phase"] == item["evaluation_package_phase"]:
                runtime.append(read(bundle / material["path"] / "package.json"))
        runtime.extend(item["provided_evidence"].get("historical_mcp_packages", []))
        observations = [{"package_id": p["package_id"], "environment_id": p["environment_id"],
            **{k: o[k] for k in ("observation_id", "tool_name", "arguments", "observed_at")}}
            for p in runtime for o in p["observations"] if o["tool_name"] in TOOLS.get(case["id"], ())]
        if case["category"] == "doc_qa":
            points = item["ai_point_suggestions"]
        else:
            points = [{"point": point, "ai_explanation": note,
                "candidate_references": item["suggested_document_references"],
                "candidate_observations": observations,
                "public_native_attachment": str((bundle / "provided-evidence" / (case["id"] + ".json")).resolve())
                    if item["provided_evidence"] else None,
                "ai_status": "needs_human_question_interpretation" if case["id"] == "dev-gap-04" else "candidate_review_not_gold"}
                for point, note in zip(case["required_points"], NOTES[case["id"]], strict=True)]
            if case["id"] == "dev-gap-04" and clarified is not None:
                points[0]["ai_explanation"] = ("实际两份Celery5.5.3资料是默认prefetch=4与长任务建议=1的场景差异。"
                    "用户已在本次会话确认将必答点解释为场景差异与部署版本缺口；不声称已证明官方版本矛盾。")
                for point in points:
                    point["ai_status"] = "question_interpretation_confirmed_gold_unreviewed"
        rows.append({"case": case, "points": points, "human_reviewed": False})
        lines += ["## " + case["id"], "", case["question"], "",
            "[原题及完整证据](../" + bundle.name + "/cases/" + case["id"] + ".md)", ""]
        for point in points:
            lines += ["### " + point["point"], "", point["ai_explanation"], ""]
            if point.get("candidate_observations"):
                lines += ["候选观察（均为当前或较早采样；不是已选gold）：", ""]
                lines += ["- " + o["tool_name"] + " · " + o["observed_at"] + " · " + o["observation_id"] for o in observations]
                lines += [""]
        if case["id"] == "dev-gap-04":
            lines += ["**用户已确认按场景差异与部署版本缺口解释；仍未签署gold。**" if clarified else
                "**待真人解释：必答点的版本冲突措辞与实际同版本的场景建议差异不完全一致；不得自动签通过。**", ""]
    assert len(rows) == 60 and sum(len(r["points"]) for r in rows) == 120
    assert len(NOTES) == 36
    result = {"schema_version": "support-all-point-ai-proposals-v1", "human_reviewed": False, "gold_selected": False,
        "formal_quality_evaluation": False, "source_bundle_sha256": digest(bundle / "review.json"),
        "cases": rows, "pending_question_interpretation": [] if clarified else ["dev-gap-04"],
        "user_question_interpretation": clarified,
        "interpretation_source_sha256": digest(interpretation) if clarified else None}
    write(output / "proposals.json", result)
    (output / "review.md").write_text("\n".join(lines), encoding="utf-8")
    write(output / "manifest.json", {p.name: digest(p) for p in output.iterdir() if p.is_file()})
    return {"cases": len(rows), "points": 120, "human_reviewed": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--question-interpretation", type=Path)
    args = parser.parse_args()
    print(json.dumps(prepare(args.bundle, args.output, args.question_interpretation)))
