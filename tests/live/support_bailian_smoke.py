"""Opt-in actual Bailian adapter acceptance; never part of default pytest.

Only fixed public test strings are sent. No .env content or API key is emitted.
Stops at the first failure and retains a safe, explicit acceptance record.
"""

import argparse
import asyncio
import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from techresearch.config import settings
from techresearch.providers import Bailian


class ConfigurationReply(BaseModel):
    status: Literal["ok"]


async def run(output):
    config = settings()
    record = {
        "checked_at": datetime.now(UTC).isoformat(),
        "scope": "actual Bailian adapters on fixed test strings, no diagnostic-quality claim",
        "configuration": {key: getattr(config, key) for key in (
            "chat_model", "embedding_model", "embedding_dimensions", "rerank_model",
        )},
        "model_key_configured": bool(config.dashscope_api_key),
        "stages": [],
        "status": "running",
    }
    provider = Bailian(config)
    stage = "configuration"
    try:
        if not config.dashscope_api_key:
            raise ValueError("missing_key")
        stage = "structured_chat"
        reply = await provider.generate("这是连接验收，只按指定schema返回JSON。", "返回status为ok。", ConfigurationReply)
        assert reply.status == "ok"
        record["stages"].append({"stage": stage, "status": "passed"})
        print(json.dumps({"stage": stage, "status": "passed"}), flush=True)

        stage = "supplier_stream"
        pieces = [piece async for piece in provider.stream_text("这是连接验收，回答保持简短。", "只输出一句：真实模型连接验证通过。")]
        content = "".join(pieces)
        assert pieces and content.strip() and provider.calls[-1]["status"] == "completed"
        record["stages"].append({"stage": stage, "status": "passed", "delta_count": len(pieces), "characters": len(content)})
        print(json.dumps(record["stages"][-1]), flush=True)

        documents = [
            "Celery worker从消息队列接收并处理异步任务。",
            "PostgreSQL是关系型数据库，用于持久化业务记录。",
            "HTTP下游响应超过设定时间时，调用方可能收到超时错误。",
        ]
        stage = "embedding"
        vectors = await provider.embed(documents)
        assert len(vectors) == len(documents)
        assert all(len(vector) == 1024 and all(math.isfinite(number) for number in vector) for vector in vectors)
        record["stages"].append({"stage": stage, "status": "passed", "vectors": len(vectors), "dimensions": 1024})
        print(json.dumps(record["stages"][-1]), flush=True)

        stage = "rerank"
        ranking = await provider.rerank("哪个组件负责接收和执行队列中的任务？", documents)
        assert len(ranking) == len(documents)
        assert {index for index, _ in ranking} == set(range(len(documents)))
        assert all(math.isfinite(score) for _, score in ranking)
        record["stages"].append({"stage": stage, "status": "passed", "ranked_documents": len(ranking), "top_document_index": ranking[0][0]})
        print(json.dumps(record["stages"][-1]), flush=True)
        record["status"] = "passed"
    except Exception as exc:
        record["status"] = "failed"
        safe_error = {"stage": stage, "status": "failed", "error_type": type(exc).__name__}
        current = exc
        while current is not None:
            status = getattr(current, "status_code", None)
            if isinstance(status, int):
                safe_error["http_status"] = status
                body = getattr(current, "body", None)
                if isinstance(body, dict):
                    error = body.get("error", body)
                    if isinstance(error, dict):
                        for key in ("code", "type", "message"):
                            value = error.get(key)
                            if isinstance(value, str):
                                value = value.replace(config.dashscope_api_key, "[redacted]")
                                safe_error["provider_" + key] = re.sub(r"sk-[A-Za-z0-9_-]+", "[redacted]", value)[:500]
                break
            current = current.__cause__
        record["stages"].append(safe_error)
        print(json.dumps(safe_error), flush=True)
    finally:
        record["adapter_calls"] = provider.calls
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("x", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    return 0 if record["status"] == "passed" else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true", help="Explicitly authorize actual provider requests")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.execute:
        parser.error("Actual model requests require --execute")
    if args.output.exists():
        parser.error("Choose a new output path; historical acceptance is immutable")
    return asyncio.run(run(args.output))


if __name__ == "__main__":
    raise SystemExit(main())
