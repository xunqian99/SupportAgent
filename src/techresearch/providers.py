import asyncio
import hashlib
import json
import math
import re
import time
from copy import deepcopy
from functools import partial
from typing import TypeVar

import httpx
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ValidationError

from .config import Settings, compose_stream_parameters, decision_response_mode

T = TypeVar("T", bound=BaseModel)


class ProviderError(RuntimeError):
    pass


class StructuredResponseError(ProviderError):
    """A response violates the declared schema, with bounded public details."""

    code = "structured_response_invalid"

    def __init__(self, diagnostics):
        super().__init__("模型未返回符合规格的结构化结果")
        self._diagnostics = deepcopy(diagnostics)

    @property
    def diagnostics(self):
        return deepcopy(self._diagnostics)


def _exact_int(value) -> bool:
    return type(value) is int


def _finite_number(value) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(float(value))
    except (ValueError, OverflowError):
        return False


def _structured_text(content: str) -> str:
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())


def _structured_root_type(content: str) -> str:
    try:
        value = json.loads(_structured_text(content))
    except (ValueError, RecursionError):
        return "invalid_json"
    return {dict: "object", list: "array", str: "string", int: "number", float: "number",
            bool: "boolean", type(None): "null"}[type(value)]


def parse_json_response[T: BaseModel](content: str, schema: type[T]) -> T:
    text = _structured_text(content)
    if not text:
        raise StructuredResponseError(_structured_diagnostics("empty_response"))
    diagnostics = None
    try:
        return schema.model_validate_json(text)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
        if any(error.get("type") == "json_invalid" for error in errors):
            diagnostics = _structured_diagnostics("json_invalid")
        else:
            known_fields = schema.model_fields
            known_types = {
                "missing", "string_type", "literal_error", "extra_forbidden", "int_parsing",
                "value_error", "int_type", "float_type", "float_parsing", "bool_type",
                "bool_parsing", "dict_type", "list_type", "model_type", "none_required",
                "string_too_long", "string_too_short", "too_long", "too_short",
                "greater_than", "greater_than_equal", "less_than", "less_than_equal",
                "finite_number", "enum",
            }
            selected, seen = [], set()
            for error in errors:
                error_type = error.get("type")
                error_type = error_type if error_type in known_types else "validation_error"
                location = error.get("loc", ())
                first = location[0] if location else None
                field = first if type(first) is str and first in known_fields else "$"
                identity = (error_type, field)
                if identity not in seen:
                    selected.append({"type": error_type, "path": [field]})
                    seen.add(identity)
                if len(selected) == 8:
                    break
            diagnostics = {"category": "schema_validation", "errors": selected or [
                {"type": "validation_error", "path": ["$"]},
            ]}
    except ValueError:
        diagnostics = {"category": "schema_validation", "errors": [
            {"type": "validation_error", "path": ["$"]},
        ]}
    # Raise outside the handling block. Pydantic's exception can contain the
    # complete raw response, including arbitrary field names and custom input.
    # Neither __cause__ nor __context__ may retain that private exception.
    raise StructuredResponseError(diagnostics)


def _structured_diagnostics(category):
    return {"category": category, "errors": [{"type": category, "path": ["$"]}]}


def require_evidence(evidence: list) -> None:
    if not evidence:
        raise ProviderError("没有可核验资料，不能生成有依据的回答")


def text_chat_messages(system: str, prompt: str) -> list[dict]:
    """Exact plain-text messages shared by compose sizing and the adapter."""
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ]


def structured_chat_messages(system: str, prompt: str, schema: type[BaseModel]) -> list[dict]:
    """One source for actual adapter text and pre-request context sizing."""
    return text_chat_messages(
        system + "\n只返回JSON，严格遵守此schema：" + json.dumps(schema.model_json_schema(), ensure_ascii=False), prompt,
    )


class Bailian:
    """LangChain chat adapter plus independent embedding/rerank adapters.

    No rule-based fallback. Usage stays unknown when provider omits it.
    """

    def __init__(self, config: Settings, client: httpx.AsyncClient | None = None):
        self.config = config
        self.client = client
        self.calls: list[dict] = []
        self.tracing = None
        if config.langfuse_public_key and config.langfuse_secret_key:
            try:
                from langfuse import Langfuse

                self.tracing = Langfuse(
                    public_key=config.langfuse_public_key,
                    secret_key=config.langfuse_secret_key,
                    base_url=config.langfuse_base_url,
                )
            except Exception:
                self.calls.append({"kind": "tracing_error", "usage": None})

    @property
    def embedding_profile(self) -> dict:
        return {"model": self.config.embedding_model, "dimensions": self.config.embedding_dimensions,
                "profile_version": "bailian-v1"}

    def structured_format(self, schema: type[BaseModel]) -> dict:
        mode = decision_response_mode(self.config)
        if mode == "json_object":
            return {"type": mode}
        name = re.sub(r"[^A-Za-z0-9_-]", "_", schema.__name__)[:64] or "structured_response"
        return {"type": mode, "json_schema": {"name": name, "strict": True,
                                                "schema": schema.model_json_schema()}}

    @staticmethod
    def _usage(value):
        if type(value) is not dict:
            return None
        counters = {key: count for key, count in value.items()
                    if key in {"prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"}
                    and type(count) is int and count >= 0}
        return counters or None

    async def _post(self, url: str, data: dict, *, validate=None):
        if not self.config.dashscope_api_key:
            raise ProviderError("缺少 DASHSCOPE_API_KEY")
        owned = self.client is None
        client = self.client or httpx.AsyncClient(timeout=45)
        try:
            for attempt in range(2):
                started = time.monotonic()
                record = {
                    "kind": "embedding" if url.endswith("/embeddings") else "rerank",
                    "model": data["model"],
                    "usage": None,
                    "response_valid": None,
                    "input_count": len(data["input"]) if type(data["input"]) is list
                    else len(data["input"].get("documents", [])),
                    "input_sha256": hashlib.sha256(json.dumps(
                        data["input"], ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                        allow_nan=False,
                    ).encode("utf-8")).hexdigest(),
                }
                if "dimensions" in data:
                    record["dimensions"] = data["dimensions"]
                try:
                    response = await client.post(
                        url,
                        json=data,
                        headers={"Authorization": f"Bearer {self.config.dashscope_api_key}"},
                    )
                    if response.is_error:
                        record["error"] = f"HTTP {response.status_code}"
                        if response.status_code in {429, 502, 503, 504} and attempt == 0:
                            await asyncio.sleep(0.5)
                            continue
                        raise ProviderError(f"百炼请求失败 HTTP {response.status_code}")
                    record["response_valid"] = False
                    result = response.json()
                    if type(result) is not dict:
                        raise ProviderError("百炼响应格式不符")
                    record["usage"] = self._usage(result.get("usage"))
                    checked = validate(result) if validate is not None else result
                    record["response_valid"] = True
                    return checked
                except ProviderError:
                    record.setdefault("error", "invalid_response")
                    raise
                except (httpx.HTTPError, ValueError) as exc:
                    record["error"] = type(exc).__name__
                    raise ProviderError(f"百炼连接或响应错误: {type(exc).__name__}") from exc
                finally:
                    record["seconds"] = time.monotonic() - started
                    self.calls.append(record)
            raise AssertionError("unreachable")
        finally:
            if owned:
                await client.aclose()

    async def generate(self, system: str, prompt: str, schema: type[T]) -> T:
        if not self.config.dashscope_api_key:
            raise ProviderError("缺少 DASHSCOPE_API_KEY")
        started = time.monotonic()
        callbacks = []
        if self.config.langfuse_public_key and self.config.langfuse_secret_key:
            try:
                from langfuse.langchain import CallbackHandler

                callbacks.append(CallbackHandler(public_key=self.config.langfuse_public_key))
            except Exception:
                pass  # Own audit remains authoritative; tracing is optional.
        client = self.client
        response_format = self.structured_format(schema)
        record = {"kind": "chat", "model": self.config.chat_model, "enable_thinking": False, "usage": None,
                  "status": "failed", "response_valid": None, "finish_reason": None,
                  "structured_output_mode": response_format["type"],
                  "response_format_sha256": hashlib.sha256(json.dumps(response_format, ensure_ascii=False,
                      separators=(",", ":"), sort_keys=response_format["type"] == "json_schema").encode()).hexdigest()}
        try:
            if client is None:
                client = httpx.AsyncClient(timeout=45)
            model = ChatOpenAI(
                api_key=self.config.dashscope_api_key,
                base_url=self.config.model_base_url,
                model=self.config.chat_model,
                temperature=0,
                timeout=45,
                max_retries=0,
                http_async_client=client,
                extra_body={"enable_thinking": False},
            ).bind(response_format=response_format)
            result = await model.ainvoke(
                [SystemMessage(content=message["content"]) if message["role"] == "system" else HumanMessage(content=message["content"])
                 for message in structured_chat_messages(system, prompt, schema)],
                config={"callbacks": callbacks},
            )
            record["usage"] = result.usage_metadata
            metadata = getattr(result, "response_metadata", None)
            finish = metadata.get("finish_reason") if type(metadata) is dict else None
            record["finish_reason"] = finish if type(finish) is str and finish in {
                "stop", "length", "content_filter", "tool_calls", "function_call",
            } else None
            if record["finish_reason"] == "length":
                raise StructuredResponseError(_structured_diagnostics("truncated_response"))
            if record["finish_reason"] == "content_filter":
                raise ProviderError("模型响应被内容过滤，未得到可用结构化结果")
            record["response_root_type"] = _structured_root_type(str(result.content))
            checked = parse_json_response(str(result.content), schema)
            record.update(status="completed", response_valid=True)
            return checked
        except StructuredResponseError as exc:
            record.update(response_valid=False, structured_error=exc.diagnostics)
            raise
        except asyncio.CancelledError:
            record["status"] = "cancelled"
            raise
        except ProviderError:
            raise
        except Exception as exc:
            # Do not echo SDK exception bodies: some contain prompts or credentials.
            record["error"] = type(exc).__name__
            raise ProviderError(f"模型调用失败: {type(exc).__name__}") from exc
        finally:
            try:
                if self.client is None and client is not None:
                    await client.aclose()
            finally:
                record["seconds"] = time.monotonic() - started
                self.calls.append(record)

    async def stream_text(self, system: str, prompt: str):
        """Yield supplier text deltas once; partial streams are never restarted."""
        if not self.config.dashscope_api_key:
            raise ProviderError("缺少 DASHSCOPE_API_KEY")
        stream_parameters = compose_stream_parameters(self.config)
        started = time.monotonic()
        record = {"kind": "chat_stream", "model": self.config.chat_model,
                  "usage": None, "first_text_seconds": None, "status": "failed",
                  **stream_parameters}
        stream = None
        client = self.client
        try:
            if client is None:
                client = httpx.AsyncClient(timeout=45)
            callbacks = []
            if self.config.langfuse_public_key and self.config.langfuse_secret_key:
                try:
                    from langfuse.langchain import CallbackHandler

                    callbacks.append(CallbackHandler(public_key=self.config.langfuse_public_key))
                except Exception:
                    pass  # Local call audit remains independent of optional tracing.
            model = ChatOpenAI(
                api_key=self.config.dashscope_api_key, base_url=self.config.model_base_url,
                model=self.config.chat_model, temperature=0, timeout=45,
                max_retries=0, max_tokens=4096, stream_usage=True,
                http_async_client=client, extra_body=stream_parameters,
            )
            messages = [
                SystemMessage(content=item["content"]) if item["role"] == "system" else HumanMessage(content=item["content"])
                for item in text_chat_messages(system, prompt)
            ]
            stream = model.astream(messages, config={"callbacks": callbacks})
            finish_reason = None
            async for piece in stream:
                if piece.usage_metadata is not None:
                    record["usage"] = piece.usage_metadata
                text = piece.content
                if not isinstance(text, str):
                    raise ProviderError("模型流正文格式错误")
                if text:
                    if finish_reason is not None:
                        raise ProviderError("模型流结束标记后仍有正文")
                    if record["first_text_seconds"] is None:
                        record["first_text_seconds"] = time.monotonic() - started
                    yield text
                reason = piece.response_metadata.get("finish_reason")
                if reason is not None:
                    finish_reason = reason
            if record["first_text_seconds"] is None:
                raise ProviderError("模型返回空的回答流")
            if finish_reason != "stop":
                raise ProviderError("模型回答流未正常完成")
            record["status"] = "completed"
        except (asyncio.CancelledError, GeneratorExit):
            record["status"] = "cancelled"
            raise
        except ProviderError as exc:
            record["error"] = type(exc).__name__
            raise
        except Exception as exc:
            record["error"] = type(exc).__name__
            raise ProviderError(f"模型流调用失败: {type(exc).__name__}") from exc
        finally:
            try:
                if stream is not None:
                    await stream.aclose()
            finally:
                try:
                    if self.client is None and client is not None:
                        await client.aclose()
                finally:
                    record["seconds"] = time.monotonic() - started
                    self.calls.append(record)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for i in range(0, len(texts), 10):
            batch_texts = texts[i : i + 10]
            data = await self._post(
                self.config.model_base_url + "/embeddings",
                {
                    "model": self.config.embedding_model,
                    "input": batch_texts,
                    "dimensions": self.config.embedding_dimensions,
                    "encoding_format": "float",
                },
                validate=partial(self._embedding_response, expected=len(batch_texts)),
            )
            vectors.extend(data)
        return vectors

    def _embedding_response(self, data, expected):
        try:
            rows = data["data"]
            if type(rows) is not list or len(rows) != expected:
                raise ValueError("count")
            indexes = [row["index"] for row in rows]
            if any(not _exact_int(index) for index in indexes) or set(indexes) != set(range(expected)):
                raise ValueError("index")
            vectors = []
            for row in sorted(rows, key=lambda item: item["index"]):
                embedding = row["embedding"]
                if (type(embedding) is not list or len(embedding) != self.config.embedding_dimensions
                        or any(not _finite_number(value) for value in embedding)):
                    raise ValueError("dimension")
                vectors.append([float(value) for value in embedding])
            return vectors
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError("Embedding 响应数量或维度不符") from exc

    async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
        if not documents:
            return []
        return await self._post(
            self.config.rerank_url,
            {
                "model": self.config.rerank_model,
                "input": {"query": query, "documents": documents},
                "parameters": {"return_documents": False, "top_n": min(30, len(documents))},
            },
            validate=lambda response: self._rerank_response(response, len(documents)),
        )

    @staticmethod
    def _rerank_response(data, document_count):
        try:
            rows = data["output"]["results"]
            if type(rows) is not list or len(rows) > min(30, document_count):
                raise ValueError("results")
            result = []
            for row in rows:
                index, score = row["index"], row["relevance_score"]
                if not _exact_int(index) or not _finite_number(score) or not 0.0 <= float(score) <= 1.0:
                    raise ValueError("score")
                result.append((index, float(score)))
            if len({i for i, _ in result}) != len(result) or any(
                i < 0 or i >= document_count for i, _ in result
            ):
                raise ValueError("index")
            return result
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderError("Rerank 响应格式不符") from exc
