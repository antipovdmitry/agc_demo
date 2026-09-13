"""
Низкоуровневый клиент OpenRouter.

Собственная реализация, без LLM-SDK: обращаемся к HTTP API напрямую через httpx
со stream=True и самостоятельно парсим SSE-поток. Это внутренняя механика —
выше по стеку (agent.py) её уже не видно, там просто `async for token in stream_chat(...)`.
"""

import asyncio
import json
import os
from typing import AsyncIterator

import httpx

MODEL_TIMEOUT = 120.0  # весь вызов, включая непрерывный поток reasoning
DEFAULT_REASONING_EFFORT = os.environ.get("DEFAULT_REASONING_EFFORT", "low")

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


def _headers() -> dict:
    """Заголовки запроса. Ключ читаем ЗДЕСЬ, а не на импорте модуля.

    Без ключа модуль обязан импортироваться: тогда агент поднимается и полигон
    /tools работает в ручном режиме (реестр, исходники, вызовы инструментов) —
    модель для этого не нужна. Ошибка возникает только когда к модели реально
    пошли.
    """
    key = os.environ.get("OPENROUTER_API_KEY", "")
    if not key:
        raise RuntimeError(
            "OPENROUTER_API_KEY не задан — вызовы модели недоступны. "
            "Положи ключ в .env и выполни docker compose up -d agent."
        )
    return {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        # Эти два заголовка OpenRouter рекомендует, но не требует.
        "HTTP-Referer": "http://localhost:5173",
        # Только ASCII/Latin-1: значение HTTP-заголовка — кириллица здесь приведёт
        # к UnicodeEncodeError. Это лишь метка в аналитике OpenRouter.
        "X-Title": "Course Demo",
    }


def _payload(messages, model, temperature, top_p, reasoning_effort):
    # Учебный протокол — JSON в content, native tool calls здесь не исполняются.
    payload = {"model": model, "messages": messages, "tool_choice": "none"}
    if temperature is not None:
        payload["temperature"] = temperature
    if top_p is not None:
        payload["top_p"] = top_p
    effort = reasoning_effort or DEFAULT_REASONING_EFFORT
    if effort not in {"default", "low", "medium", "high", "max"}:
        raise ValueError("неизвестный reasoning_effort")
    # У Nemo reasoning нет. Для новых моделей оставляем настройки провайдера;
    # поддерживаемые уровни выбранных моделей проверены через /api/v1/models.
    if effort != "default" and model in {
        "deepseek/deepseek-v4-flash-0731", "qwen/qwen3.7-flash", "openai/gpt-oss-20b"
    }:
        payload["reasoning"] = {"effort": effort}
    return payload


def _check_error(body):
    if body.get("error"):
        error = body["error"]
        message = error.get("message", str(error)) if isinstance(error, dict) else str(error)
        raise RuntimeError(f"OpenRouter: {message[:500]}")


async def stream_chat(
    messages: list[dict],
    model: str,
    temperature: float | None = None,
    top_p: float | None = None,
    reasoning_effort: str | None = None,
) -> AsyncIterator[dict]:
    """SSE: content, отдельный reasoning и usage провайдера.

    Ошибка внутри HTTP 200, обрыв и ответ без content — ошибки, а не успешный
    пустой ответ. httpx ограничивает ожидание очередных байтов; asyncio.timeout
    дополнительно ограничивает весь вызов, даже когда reasoning идёт непрерывно.
    """
    payload = _payload(messages, model, temperature, top_p, reasoning_effort)
    payload.update(stream=True, stream_options={"include_usage": True})
    has_text = False
    finished = False
    finish_reason = None
    async with asyncio.timeout(MODEL_TIMEOUT):
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
            async with client.stream("POST", OPENROUTER_URL, headers=_headers(), json=payload) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode(errors="replace")
                    raise RuntimeError(f"OpenRouter {resp.status_code}: {body[:500]}")
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        finished = True
                        break
                    try:
                        chunk = json.loads(data)
                    except json.JSONDecodeError as e:
                        raise RuntimeError("OpenRouter: повреждён JSON в SSE-потоке") from e
                    _check_error(chunk)
                    choice = (chunk.get("choices") or [{}])[0]
                    delta = choice.get("delta") or {}
                    reasoning = delta.get("reasoning") or delta.get("reasoning_content")
                    if not reasoning:
                        reasoning = "".join(
                            d.get("text", "") or d.get("summary", "")
                            for d in delta.get("reasoning_details") or []
                            if d.get("type") in {"reasoning.text", "reasoning.summary"}
                        )
                    if reasoning:
                        yield {"type": "reasoning", "text": reasoning}
                    content = delta.get("content")
                    if content:
                        has_text = has_text or bool(content.strip())
                        yield {"type": "delta", "text": content}
                    usage = chunk.get("usage")
                    if usage and usage.get("prompt_tokens") is not None and usage.get("completion_tokens") is not None:
                        yield {
                            "type": "usage",
                            "prompt_tokens": usage["prompt_tokens"],
                            "completion_tokens": usage["completion_tokens"],
                        }
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                        finished = True
                        if finish_reason in {"error", "content_filter", "length"}:
                            raise RuntimeError(f"OpenRouter: ответ не завершён (finish_reason={finish_reason})")
    if not finished:
        raise RuntimeError("OpenRouter: поток оборвался до завершения ответа")
    if not has_text:
        raise RuntimeError(
            f"OpenRouter: модель {model} вернула пустой ответ без текста "
            f"(finish_reason={finish_reason}). Попробуй другой уровень reasoning или модель."
        )


async def complete_chat(
    messages: list[dict], model: str,
    temperature: float | None = None, top_p: float | None = None,
    reasoning_effort: str | None = None,
) -> str:
    """Нестриминговый вызов для учебных скриптов. Возвращает только content."""
    payload = _payload(messages, model, temperature, top_p, reasoning_effort)
    payload["stream"] = False
    async with asyncio.timeout(MODEL_TIMEOUT):
        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0)) as client:
            resp = await client.post(OPENROUTER_URL, headers=_headers(), json=payload)
            if resp.status_code != 200:
                raise RuntimeError(f"OpenRouter {resp.status_code}: {resp.text[:500]}")
            body = resp.json()
            _check_error(body)
            content = (body.get("choices") or [{}])[0].get("message", {}).get("content")
            if not isinstance(content, str) or not content.strip():
                raise RuntimeError(f"OpenRouter: модель {model} вернула пустой ответ без текста")
            return content
