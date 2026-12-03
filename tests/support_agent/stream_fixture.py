"""Explicit scripted text supplier for older decision-only test fixtures.

This helper is test data, never a product model or a real-provider acceptance.
The separate generate/stream methods let decision assertions stay independent
of answer requests. New streaming contracts use dedicated incremental suppliers.
"""

import json
from functools import wraps


def scripted_stream(cls):
    generate = cls.generate

    @wraps(generate)
    async def scripted_generate(self, *args, **kwargs):
        action = await generate(self, *args, **kwargs)
        if action.kind == "finish":
            self._scripted_answer = action.answer
        return action

    async def stream_text(self, system, prompt):
        entries = json.loads(prompt).get("evidence_catalog", [])
        references = "".join(f"[{entry['id']}]" for entry in entries)
        yield self._scripted_answer + references

    cls.generate, cls.stream_text = scripted_generate, stream_text
    return cls
