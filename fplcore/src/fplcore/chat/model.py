from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import httpx

from fplcore.chat.types import FinishReason, ModelTurn, ToolCall, Usage

logger = logging.getLogger("fplbud.chat")

OnText = Callable[[str], None]
Sleeper = Callable[[float], Awaitable[None]]


class LlmError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        emitted: bool = False,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable
        self.emitted = emitted


class LlmClient(Protocol):
    async def stream(
        self,
        messages: list[Any],
        *,
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        temperature: float = 0.2,
        on_text: OnText | None = None,
    ) -> ModelTurn: ...


def _headers(api_key: str, site_url: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "HTTP-Referer": site_url,
        "X-Title": "FPLBud",
    }


def _usage(raw: dict[str, Any] | None) -> Usage:
    if not raw:
        return Usage()
    details = raw.get("prompt_tokens_details") or {}
    cached = details.get("cached_tokens", raw.get("cached_tokens", 0)) or 0
    completion = raw.get("completion_tokens_details") or {}
    reasoning = completion.get("reasoning_tokens", 0) if isinstance(completion, dict) else 0
    cost = raw.get("cost")
    return Usage(
        input_tokens=int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0),
        output_tokens=int(raw.get("completion_tokens") or raw.get("output_tokens") or 0),
        cached_tokens=int(cached),
        cost_usd=float(cost) if cost is not None else None,
        reasoning_tokens=int(reasoning or 0),
    )


_REASONING_TEXT_KEYS = ("text", "summary", "data")


def merge_reasoning(slots: dict[int, dict[str, Any]], items: Any) -> None:
    """Fold streamed reasoning_details chunks into whole blocks, keyed by their index.

    The provider streams each block in pieces. Text-like fields are concatenated and every other
    field keeps its latest non-null value, so the blocks can be sent back exactly as produced.
    """
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        if not isinstance(index, int):
            index = _guess_slot(slots, item)
        slot = slots.setdefault(index, {})
        for key, value in item.items():
            if key in _REASONING_TEXT_KEYS and isinstance(value, str):
                slot[key] = str(slot.get(key) or "") + value
            elif value is not None or key not in slot:
                slot[key] = value


def _guess_slot(slots: dict[int, dict[str, Any]], item: dict[str, Any]) -> int:
    if slots:
        last = max(slots)
        previous = slots[last]
        same_id = item.get("id") is None or item.get("id") == previous.get("id")
        if previous.get("type") == item.get("type") and same_id:
            return last
        return last + 1
    return 0


def _reasoning_blocks(slots: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    return [slots[index] for index in sorted(slots)]


def _finish(raw: str | None, *, has_tools: bool) -> FinishReason:
    if raw in {"stop", "tool_calls", "length", "content_filter"}:
        return raw  # type: ignore[return-value]
    if raw == "error":
        return "error"
    if has_tools:
        return "tool_calls"
    return "stop"


def _parse_calls(slots: dict[int, dict[str, str]]) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for index in sorted(slots):
        slot = slots[index]
        raw = slot.get("arguments") or ""
        name = slot.get("name") or ""
        call_id = slot.get("id") or f"call_{index}"
        if not raw:
            calls.append(ToolCall(id=call_id, name=name, arguments={}, raw_arguments=raw))
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            calls.append(
                ToolCall(id=call_id, name=name, arguments=None, raw_arguments=raw, parse_error=str(exc))
            )
            continue
        if not isinstance(parsed, dict):
            calls.append(
                ToolCall(
                    id=call_id,
                    name=name,
                    arguments=None,
                    raw_arguments=raw,
                    parse_error="arguments were not an object",
                )
            )
            continue
        calls.append(ToolCall(id=call_id, name=name, arguments=parsed, raw_arguments=raw))
    return calls


class OpenAICompatClient:
    """Streaming tool-calling client for any OpenAI-compatible chat endpoint.

    Retries a failed call only before the first text or tool-call delta. A second
    failure uses the fallback model once. Authorization headers are never logged.

    With a reasoning effort set, the request asks the provider to think before it answers and
    returns the reasoning blocks on the ModelTurn. The loop sends them back on the assistant
    message of the next round, so the model keeps its plan across tool calls.
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        fallback_model: str = "",
        timeout: float = 60.0,
        site_url: str = "http://localhost:3000",
        transport: httpx.AsyncBaseTransport | None = None,
        sleeper: Sleeper | None = None,
        reasoning_effort: str = "",
        service_tier: str = "",
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.fallback_model = fallback_model
        self.site_url = site_url
        self.reasoning_effort = reasoning_effort.strip().lower()
        self.service_tier = service_tier.strip().lower()
        self._sleeper = sleeper
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/") + "/",
            timeout=timeout,
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def stream(
        self,
        messages: list[Any],
        *,
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        temperature: float = 0.2,
        on_text: OnText | None = None,
    ) -> ModelTurn:
        if not self.api_key:
            raise LlmError("missing LLM API key")
        if not self.model:
            raise LlmError("missing LLM model")
        try:
            return await self._once(
                self.model, messages, tools=tools, max_tokens=max_tokens, temperature=temperature, on_text=on_text
            )
        except LlmError as first:
            if first.emitted or not first.retryable:
                raise
            await self._sleep(_retry_delay(first))
            try:
                return await self._once(
                    self.model,
                    messages,
                    tools=tools,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    on_text=on_text,
                )
            except LlmError as second:
                if second.emitted or not self.fallback_model or self.fallback_model == self.model:
                    raise
                logger.warning("chat primary model failed with http %s; trying fallback", second.status)
                return await self._once(
                    self.fallback_model,
                    messages,
                    tools=tools,
                    max_tokens=max_tokens,
                    temperature=temperature,
                    on_text=on_text,
                )

    async def _sleep(self, seconds: float) -> None:
        if self._sleeper is not None:
            await self._sleeper(seconds)
            return
        import asyncio

        await asyncio.sleep(seconds)

    async def _once(
        self,
        model: str,
        messages: list[Any],
        *,
        tools: list[dict[str, Any]] | None,
        max_tokens: int,
        temperature: float,
        on_text: OnText | None,
    ) -> ModelTurn:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [message.to_api() if hasattr(message, "to_api") else message for message in messages],
            "max_tokens": max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if self.reasoning_effort and self.reasoning_effort != "none":
            # Reasoning models fix their own sampling, so temperature is left out.
            payload["reasoning"] = {"effort": self.reasoning_effort}
        else:
            payload["temperature"] = temperature
        if self.service_tier:
            payload["service_tier"] = self.service_tier
        if tools:
            payload["tools"] = tools
            payload["parallel_tool_calls"] = True
        emitted = False
        try:
            async with self._client.stream(
                "POST",
                "chat/completions",
                json=payload,
                headers=_headers(self.api_key, self.site_url),
            ) as response:
                if response.status_code >= 400:
                    body = await response.aread()
                    retryable = response.status_code == 429 or response.status_code >= 500
                    raise LlmError(
                        f"http {response.status_code}: {_error_detail(body)}",
                        status=response.status_code,
                        retryable=retryable,
                    )
                text_parts: list[str] = []
                slots: dict[int, dict[str, str]] = {}
                thinking: dict[int, dict[str, Any]] = {}
                finish: str | None = None
                usage = Usage()
                tier: str | None = None
                async for line in response.aiter_lines():
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError as exc:
                        raise LlmError("garbled stream", retryable=not emitted, emitted=emitted) from exc
                    if chunk.get("service_tier"):
                        tier = str(chunk["service_tier"])
                    if chunk.get("usage"):
                        usage = _usage(chunk["usage"])
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    choice = choices[0]
                    if choice.get("finish_reason"):
                        finish = str(choice["finish_reason"])
                    delta = choice.get("delta") or {}
                    merge_reasoning(thinking, delta.get("reasoning_details"))
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        emitted = True
                        text_parts.append(content)
                        if on_text is not None:
                            on_text(content)
                    for tool_delta in delta.get("tool_calls") or []:
                        emitted = True
                        index = int(tool_delta.get("index") or 0)
                        slot = slots.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        if tool_delta.get("id"):
                            slot["id"] += str(tool_delta["id"])
                        function = tool_delta.get("function") or {}
                        if function.get("name"):
                            slot["name"] += str(function["name"])
                        if function.get("arguments"):
                            slot["arguments"] += str(function["arguments"])
        except LlmError:
            raise
        except httpx.TimeoutException as exc:
            raise LlmError("timeout", retryable=not emitted, emitted=emitted) from exc
        except httpx.HTTPError as exc:
            raise LlmError("connection failed", retryable=not emitted, emitted=emitted) from exc
        calls = _parse_calls(slots)
        text = "".join(text_parts)
        if not text and not calls and finish != "length":
            raise LlmError("empty completion", retryable=not emitted, emitted=emitted)
        return ModelTurn(
            text=text,
            tool_calls=calls,
            finish_reason=_finish(finish, has_tools=bool(calls)),
            usage=usage,
            model=model,
            reasoning_details=_reasoning_blocks(thinking),
            service_tier=tier,
        )


def _retry_delay(error: LlmError) -> float:
    if error.status == 429:
        return 1.0
    return 0.5


def _error_detail(body: bytes) -> str:
    text = body.decode("utf-8", errors="replace").strip()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        payload = None
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict) and err.get("message"):
            text = str(err["message"])
        elif isinstance(err, str):
            text = err
    text = " ".join(text.split())
    if len(text) > 180:
        text = text[:177] + "..."
    return text or "no error body"
