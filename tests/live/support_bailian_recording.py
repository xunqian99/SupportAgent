"""Transparent, opt-in recording of the inputs submitted to Bailian.

Only public request messages are retained. Responses, private model reasoning,
configuration, credentials and exception bodies do not enter the record.
Importing this module does not load deployment settings or invoke a provider.
"""

from __future__ import annotations

import asyncio
import hashlib
from copy import deepcopy

from techresearch.providers import Bailian, structured_chat_messages, text_chat_messages
from techresearch.support.context_budget import canonical_json


def make_recording_bailian(config, *, run_id, round_number):
    class RecordingBailian(Bailian):
        def __init__(self):
            super().__init__(config)
            self.run_id = run_id
            self.round_number = round_number
            self._requests = []

        @property
        def requests(self):
            return deepcopy(self._requests)

        def _start_request(self, method, messages, response_format=None):
            wire = {"messages": messages, "response_format": response_format} if response_format is not None else messages
            record = {
                "run_id": self.run_id, "round": self.round_number,
                "call_ordinal": len(self._requests) + 1, "method": method,
                "request_sha256": hashlib.sha256(canonical_json(wire, sort_keys=response_format is not None).encode()).hexdigest(),
                "messages": messages, "status": "pending",
            }
            if response_format is not None:
                record["response_format"] = deepcopy(response_format)
            self._requests.append(record)
            return record

        async def generate(self, system, prompt, schema):
            response_format = self.structured_format(schema)
            record = self._start_request("generate", structured_chat_messages(system, prompt, schema),
                response_format if response_format["type"] == "json_schema" else None)
            try:
                result = await super().generate(system, prompt, schema)
            except (asyncio.CancelledError, GeneratorExit):
                record["status"] = "cancelled"
                raise
            except BaseException:
                record["status"] = "failed"
                raise
            record["status"] = "completed"
            return result

        async def stream_text(self, system, prompt):
            record = self._start_request("stream_text", text_chat_messages(system, prompt))
            stream = None
            explicit_close = False
            try:
                stream = super().stream_text(system, prompt)
                async for piece in stream:
                    yield piece
                record["status"] = "completed"
            except asyncio.CancelledError:
                record["status"] = "cancelled"
                raise
            except GeneratorExit:
                explicit_close = True
                record["status"] = "cancelled"
                raise
            except BaseException:
                record["status"] = "failed"
                raise
            finally:
                if stream is not None:
                    try:
                        await stream.aclose()
                    except BaseException as exc:
                        # A close error cannot replace the original stream or
                        # cancellation exception. On normal exhaustion it is
                        # itself an actual failure and is propagated unchanged.
                        # GeneratorExit from explicit aclose is normal close
                        # control, not a caller/source failure to preserve.
                        if record["status"] == "completed" or explicit_close:
                            record["status"] = "cancelled" if isinstance(exc, asyncio.CancelledError) else "failed"
                            raise

    return RecordingBailian()

