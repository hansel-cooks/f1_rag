"""Deterministic fake provider for tests and offline development.

Its output is derived only from the request, so the same request always gives the same
response. It never contacts a network and never records itself as a real model.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from app.llm.base import LLMRequest, LLMResponse, TokenUsage


def _approx_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _fill(schema: dict[str, Any], seed: str) -> Any:
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), "null")
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object":
        props = schema.get("properties", {})
        return {k: _fill(v, f"{seed}.{k}") for k, v in props.items()}
    if t == "array":
        return [_fill(schema.get("items", {"type": "string"}), seed + "[0]")]
    if t in ("integer", "number"):
        return 0
    if t == "boolean":
        return False
    if t == "null":
        return None
    return f"fake:{hashlib.sha256(seed.encode()).hexdigest()[:8]}"


class FakeProvider:
    name = "fake"

    def __init__(self, model: str = "fake-deterministic-v1") -> None:
        self.model = model

    def generate(self, request: LLMRequest) -> LLMResponse:
        seed = hashlib.sha256((request.system + "\n" + request.prompt).encode()).hexdigest()
        if request.json_schema is not None:
            data = _fill(request.json_schema, seed)
            text = json.dumps(data, sort_keys=True)
        else:
            data = None
            text = f"[fake response {seed[:12]}]"
        usage = TokenUsage(_approx_tokens(request.system + request.prompt), _approx_tokens(text))
        usage = TokenUsage(usage.input_tokens, usage.output_tokens,
                           usage.input_tokens + usage.output_tokens)
        return LLMResponse(text=text, data=data, provider=self.name, model=self.model,
                           usage=usage, latency_ms=0.0, finish_reason="stop")
