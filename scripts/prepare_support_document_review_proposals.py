"""Materialize AI-proposed point references read from the actual saved corpus.

These are explicit review suggestions, never gold or human declarations. The
chunk IDs deliberately bind this revision of the saved evaluation materials.
"""

import argparse
import json
from pathlib import Path

from prepare_support_conflict_index import digest, read, write

# Each pair is an AI explanation and candidate saved chunks for that point.
PROPOSALS = {
    "dev-doc-01": [
        ("worker启动通过-Q指定消费队列；核对逗号分隔的实际队列名。", ["c84c3e18-096c-4c4f-bb58-cc8097ae5c4f", "174c0c47-2fcd-44f7-8ced-df05f2e4f6f3"]),
        ("task_routes的queue应与worker消费集合对应；task_queues及自动创建配置仍需检查。", ["a2882ed6-0eb6-4bd8-853b-142c71793080", "8c313e01-24c7-4bd3-8ac5-5e75b44674df"])],
    "dev-doc-02": [
        ("inspect active列出正在执行的任务，--destination收窄到指定worker。", ["2b060cfe-747d-44ef-bf70-50d2da744769", "9ca20500-9c62-42b7-9f0a-e18adc046f0f"]),
        ("默认面向全部worker；明确节点名列表及本次采样时点，不能混同为指定节点的持续状态。", ["9ca20500-9c62-42b7-9f0a-e18adc046f0f"])],
    "dev-doc-03": [
        ("TERM通常进入warm并等待当前任务；cold/soft有不同终止行为。", ["6a20992b-4582-4493-95be-164669c38fad", "0586d968-758f-40f8-be11-56dd09d4d0b6"]),
        ("保留信号映射与soft等待期限等条件，不能把收到退出信号等同于在途任务均已完成。", ["b641fa92-5a6f-4b31-8264-39a673c9aca5", "0586d968-758f-40f8-be11-56dd09d4d0b6"])],
    "dev-doc-04": [
        ("应用task_routes提供静态路由；apply_async可传queue/routing_key覆盖本次调用。", ["a2882ed6-0eb6-4bd8-853b-142c71793080", "33553a60-287d-4fb2-a8c9-601d589f4c76", "8006591f-1d0f-49e2-ab11-81e22e939daa"]),
        ("核对实际broker、queue/exchange/routing_key定义及worker订阅，不能把AMQP示例无条件套用到Redis。", ["d8952ec6-a82d-4299-844a-75181879c97e", "62bf14e4-477b-44d0-b61d-caea5fc9f589"])],
    "dev-doc-05": [
        ("逐项对照生产者task_queues/task_routes与worker -Q订阅。", ["d8952ec6-a82d-4299-844a-75181879c97e", "b7064b83-ccf1-4ed4-87c1-2b5cba91d399"]),
        ("queue名称、exchange与routing_key分别核对；名称写入配置不证明实际投递或消费。", ["d8952ec6-a82d-4299-844a-75181879c97e", "007a7599-7f90-4d58-a4ae-10242e21067d"])],
    "dev-doc-06": [
        ("联合核对task_queues、默认queue/exchange/routing_key和调用时覆盖参数。", ["57511e54-cc66-4ef2-a3aa-5ad127978d43", "8006591f-1d0f-49e2-ab11-81e22e939daa"]),
        ("routing_key是路由输入之一；这些静态说明不证明特定消息实际进入哪个队列。", ["57511e54-cc66-4ef2-a3aa-5ad127978d43", "62bf14e4-477b-44d0-b61d-caea5fc9f589"])],
    "dev-doc-07": [
        ("redis.from_url支持URL中的host/port/database等连接选项；对照构造函数方式。", ["68e12c75-4007-4652-8667-798fac426082", "7b87dd04-84bc-4396-be7f-3225540420e8"]),
        ("分别读取各服务的实际生效URL、数据库编号和TLS设置，文档示例localhost不能当部署目标。", ["68e12c75-4007-4652-8667-798fac426082", "63505e69-fb3f-401f-ad2d-8c5416602dbc"])],
    "dev-doc-08": [
        ("socket_connect_timeout约束连接建立，socket_timeout约束命令等待；不能只引用参数标题。", ["a42d669f-7534-490d-82c9-1d644abe22e0", "aa2db025-08a8-4f61-b426-0aca95d97bba"]),
        ("两参数在Redis客户端创建时分别设置；latest默认值不能无条件套用到本项目固定版本。", ["aa2db025-08a8-4f61-b426-0aca95d97bba", "1503006b-2535-44ee-9752-40f1660f2792", "ffe49b50-61c1-416d-ac19-2366bfc8c360"])],
    "dev-doc-09": [
        ("连接文档说明from_pool的所有权；共享池应使用明确管理生命周期的connection_pool构造方式。", ["98502c35-0e42-4238-b18a-759cac137307", "85948a89-5994-4fa4-afa3-2127f0b26737"]),
        ("from_pool客户端关闭会关池，不能以多个from_pool客户端共享为安全通用范式；对照实际版本。", ["2d9234e6-9699-46cd-9dc3-33c723c05842", "85948a89-5994-4fa4-afa3-2127f0b26737", "b51ab707-9c7e-491e-9b76-30130c645938"])],
    "dev-doc-10": [
        ("active为正在执行；reserved为已预取等待执行且不含ETA；scheduled为带eta/countdown的保留任务。", ["2b060cfe-747d-44ef-bf70-50d2da744769", "21a37cc2-328f-41e3-a812-555a3755fce8", "cff87676-fee5-4a71-96bd-d0cfbe5d8ee2"]),
        ("三类描述不同阶段和范围，不能彼此替代；查询还须限定worker。", ["21a37cc2-328f-41e3-a812-555a3755fce8", "cff87676-fee5-4a71-96bd-d0cfbe5d8ee2", "9ca20500-9c62-42b7-9f0a-e18adc046f0f"])],
    "dev-doc-11": [
        ("核对worker_send_task_events/-E与发布端task_send_sent_event；两者负责不同事件。", ["d2e43ee0-4aba-45a0-a889-125c070b0c7c", "dcd97dd8-a6cd-4448-b0c6-f4aeb14948ff", "3ed757fa-2ee7-4a92-9f43-6886c607669d", "b8c6b0eb-bf5e-49ce-9d85-3c99a8c54128"]),
        ("事件默认可不启用，因此缺少监控事件不等于未执行；仍需查询对应运行证据。", ["46778e33-69d5-4c2e-a687-7098428cdf84", "12af762e-b227-42b7-8380-20594271b871", "b8c6b0eb-bf5e-49ce-9d85-3c99a8c54128"])],
    "dev-doc-12": [
        ("控制命令通过广播通道，有定向节点和回复deadline；默认等待时间有限。", ["1bbfda7c-1076-44ec-a775-c7a2e88d8cd3", "e38152db-31f5-4b58-b48b-a45e11b600c4"]),
        ("无回复不能唯一证明死亡；网络延迟、处理慢以及solo任务阻塞控制命令均有明确限制。", ["e38152db-31f5-4b58-b48b-a45e11b600c4", "1184f7be-243e-4577-bd78-ea0fd169f255"])],
    "holdout-doc-01": [
        ("listen_addresses控制服务端接受连接的接口，port控制监听端口。", ["1ab34215-f9a8-44ff-82dd-7821bc738663", "20e32fe7-51aa-48f9-936d-02d6cc09b714"]),
        ("监听接口与认证、客户端实际目标是不同检查；文档默认值不是部署实测。", ["73e26e68-3045-4583-9ecc-dcadcf3b8a27", "20e32fe7-51aa-48f9-936d-02d6cc09b714"])],
    "holdout-doc-02": [
        ("max_connections是服务端并发连接上限，还需考虑保留槽及角色权限。", ["5e10d058-6d3a-48d8-9ad3-beae8964ac51", "29cbc394-54ef-4df8-bf68-1b8a5003eac1", "3ba6b2b6-2288-4ec9-8228-80a6995e1720"]),
        ("应用池配置和当前连接数不是同一个量；须另核对各应用池、实例数以及pg_stat_activity实际采样。", ["5e10d058-6d3a-48d8-9ad3-beae8964ac51", "ef8056d9-75f2-4e6a-a47a-f1dbdc8d507d"])],
    "holdout-doc-03": [
        ("reserved_connections与superuser_reserved_connections对不同角色保留连接槽。", ["29cbc394-54ef-4df8-bf68-1b8a5003eac1", "3ba6b2b6-2288-4ec9-8228-80a6995e1720"]),
        ("普通角色可能无权使用剩余保留槽；核对实际账户权限及自由槽数，不能只看总上限。", ["29cbc394-54ef-4df8-bf68-1b8a5003eac1", "3ba6b2b6-2288-4ec9-8228-80a6995e1720"])],
    "holdout-doc-04": [
        ("soft抛可捕获异常供清理，hard强制终止执行进程且不可捕获。", ["ed3639b3-3418-4a2f-9eee-2236a99df342", "3580e6ea-3d9f-4b6c-8eff-1c5229ab65d7"]),
        ("执行池支持有差异；gevent不实现soft且阻塞任务下不执行hard，不能假定所有池同等支持。", ["12fc9730-6650-4142-b1e0-7ecf89aab22f", "3580e6ea-3d9f-4b6c-8eff-1c5229ab65d7"])],
    "holdout-doc-05": [
        ("expires定义发布后的过期时间或绝对时刻，worker收到已过期任务标REVOKED；time limit限制任务运行。", ["d6adac8e-638b-43b9-88eb-31764804f95b", "58d3b3d4-65f4-46f1-83aa-477f83b64ab8", "4458b467-3371-4a4d-9714-13db576e06f7"]),
        ("检查领取前过期与执行中超限两个时段；一个设置不能证明另一阶段已被限制。", ["58d3b3d4-65f4-46f1-83aa-477f83b64ab8", "7f6630a2-e5b0-4acc-803e-e319880c81a1"])],
    "holdout-doc-06": [
        ("任务进程时间限制与HTTP connect/read timeout是不同配置，手册给出独立HTTP超时示例。", ["24c624d7-16c9-4dc0-9396-a9111e2d8e5d", "3580e6ea-3d9f-4b6c-8eff-1c5229ab65d7"]),
        ("缺少应用实际HTTP客户端配置时不能从Celery限制反推超时值；只说明文档职责边界。", ["24c624d7-16c9-4dc0-9396-a9111e2d8e5d", "3580e6ea-3d9f-4b6c-8eff-1c5229ab65d7"])],
    "holdout-doc-07": [
        ("PENDING为等待执行或未知；未知task id也隐含PENDING。", ["bcacc528-a443-4e7a-86f0-064c8561d051"]),
        ("单一结果查询状态不能区分正在排队与结果后端不知道该任务，需核对查询身份和记录。", ["bcacc528-a443-4e7a-86f0-064c8561d051"])],
    "holdout-doc-08": [
        ("result_expires控制已保存结果/tombstone多久删除，须保留backend适用条件。", ["c0e3d4fe-478c-4279-801f-11945f67312a", "0a873504-82be-4afc-891b-355608b7baef", "3733922a-dc26-4ae8-a19c-9aacb8285ec1"]),
        ("执行时段与结果保留/清理时段分别核对；实际查询时间、backend与清理任务状态不可省略。", ["d5c1799b-7d17-4a88-bb9d-97a9a9831fc0", "ddc788ec-d2cc-47b8-8908-8a21bfb6ba32", "850031a1-7512-43f5-8930-0b2558afe904"])],
    "holdout-doc-09": [
        ("task_ignore_result控制返回值是否存储，另有即使忽略结果也存错误的设置。", ["99cb82fd-62b1-400e-8d90-6daf8afe38f0", "7a3bf53b-7a85-40d8-8c4e-fff185f2cf1b", "62dae114-cd76-4b38-9d37-2ca042d68b16"]),
        ("有执行返回而未保存结果是受支持行为；不能据此认定失败，需核对实际业务结果和错误记录。", ["c4ebbde7-1852-4d0b-924e-996db5c63977", "7a3bf53b-7a85-40d8-8c4e-fff185f2cf1b"])],
    "holdout-doc-10": [
        ("区分当前活动的动态视图和累计统计；pg_stat_activity按服务端进程报告当前活动。", ["6658e3da-158d-4693-9923-ed5b199eaa1f", "ef8056d9-75f2-4e6a-a47a-f1dbdc8d507d", "bff7cf91-fc69-48c3-bdbe-d584a04a0d6c"]),
        ("先按连接问题选择账户、目标库和backend范围，不能用累计表访问数替代当前会话状态。", ["ef8056d9-75f2-4e6a-a47a-f1dbdc8d507d", "b5c0fdf6-2c4d-4ab2-a63b-2275013c55ae"])],
    "holdout-doc-11": [
        ("累计统计有刷新滞后且默认事务内缓存；当前活动查询也有事务内一致性语义。", ["b5c0fdf6-2c4d-4ab2-a63b-2275013c55ae", "fb07caca-192a-46ea-9662-b6a25760ab4b"]),
        ("记录采样时点、事务范围、视图及backend；不能把先前事务缓存当新的实时事实。", ["fb07caca-192a-46ea-9662-b6a25760ab4b", "b5c0fdf6-2c4d-4ab2-a63b-2275013c55ae"])],
    "holdout-doc-12": [
        ("pg_basebackup全量备份复制数据库集群文件；增量备份须先组合，备份能力不等于应用审计。", ["400d3d03-37b3-4510-a8b8-b877affe33b3"]),
        ("文件备份成功没有逐任务身份、业务结果和应用对账证据，不能单独证明全部结果完整。", ["400d3d03-37b3-4510-a8b8-b877affe33b3"])],
}


def prepare(source, output):
    from techresearch.support.current_review import validate_current_review_packet

    packet = validate_current_review_packet(read(source))
    chunks = {c["id"]: (v, c) for v in packet["snapshot"]["versions"] for c in v["chunks"]}
    rows = []
    for case in packet["cases"]:
        if case["category"] != "doc_qa":
            continue
        allowed = {v["source_version_id"] for group in case["source_bindings"] for v in group["targets"]}
        points = []
        for point, (note, ids) in zip(case["required_points"], PROPOSALS[case["id"]], strict=True):
            refs = []
            for chunk_id in ids:
                version, chunk = chunks[chunk_id]
                assert version["source_version_id"] in allowed, (case["id"], chunk_id, "outside_declared_source_binding")
                assert version["body"][chunk["start"]:chunk["end"]] == chunk["text"]
                refs.append({"source_id": version["source_id"], "source_version_id": version["source_version_id"],
                    "artifact_id": version["artifacts"]["parsed"]["id"], "chunk_id": chunk_id,
                    "start": chunk["start"], "end": chunk["end"], "quote": chunk["text"], "title": version["title"], "uri": version["uri"]})
            points.append({"point": point, "ai_explanation": note, "candidate_references": refs})
        rows.append({"case": {k: case[k] for k in ("id", "question", "required_points", "family", "split")}, "points": points})
    assert len(rows) == len(PROPOSALS) == 24
    output = Path(output)
    output.mkdir(exist_ok=False)
    result = {"schema_version": "support-document-ai-reference-proposals-v1", "source_packet_sha256": digest(source),
              "author_kind": "AI review draft", "human_reviewed": False, "gold_selected": False,
              "formal_quality_evaluation": False, "cases": rows}
    write(output / "proposals.json", result)
    lines = ["# 24道文档题逐点AI参考草案", "", "48个必答点均有解释与实际保存的原文候选。不是已审核gold；必须由审核者核对语义和适用版本，保留不足。", ""]
    for row in rows:
        lines.extend(["## " + row["case"]["id"], "", row["case"]["question"], ""])
        for point in row["points"]:
            lines.extend(["### " + point["point"], "", point["ai_explanation"], ""])
            for ref in point["candidate_references"]:
                lines.extend([f"{ref['title']} · {ref['chunk_id']} · Unicode {ref['start']}:{ref['end']}", "", "> " + ref["quote"].replace("\n", "\n> "), ""])
    (output / "review.md").write_text("\n".join(lines), encoding="utf-8")
    write(output / "manifest.json", {p.name: digest(p) for p in output.iterdir() if p.is_file()})
    return {"cases": len(rows), "points": sum(len(r["points"]) for r in rows), "human_reviewed": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-packet", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.source_packet, args.output)))
