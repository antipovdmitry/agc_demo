"""
Точка входа питон-рантайма агента.

Тонкая склейка: поднимает NATS-транспорт и связывает входящие запросы с агентной
логикой. Вся механика стриминга — в nats_transport.py / openrouter.py, что именно
делает агент — в agent.py, а системный промпт хранится в system_prompt.py.
"""

import asyncio
import json
import os

from agent import (
    AgentRequest,
    Snapshot,
    Status,
    Thinking,
    Reasoning,
    ToolCall,
    Trace,
    Usage,
    build_tools_system,
    run_agent,
    run_single_step,
)
from nats_transport import (
    Responder,
    connect_with_retry,
    serve_requests,
    serve_rpc,
)
from system_prompt import load_prompt, save_prompt
from tools import registry

NATS_URL = os.environ.get("NATS_URL", "nats://nats:4222")
DEFAULT_MODEL = os.environ.get("DEFAULT_MODEL", "deepseek/deepseek-v4-flash-0731")
REQUESTS_SUBJECT = "agent.requests"
PROMPT_GET_SUBJECT = "agent.system_prompt.get"
PROMPT_SET_SUBJECT = "agent.system_prompt.set"
TOOLS_LIST_SUBJECT = "agent.tools.list"
TOOLS_PROMPT_SUBJECT = "agent.tools.prompt"
TOOLS_CALL_SUBJECT = "agent.tools.call"
TOOLS_STEP_SUBJECT = "agent.tools.step"


async def on_request(req: dict, responder: Responder) -> None:
    """Мост: NATS-запрос → агент → токены обратно. Транспортных деталей тут нет."""
    agent_req = AgentRequest(
        messages=req.get("messages") or [],
        model=req.get("model") or DEFAULT_MODEL,
        mode=req.get("mode") or "llm",
        temperature=req.get("temperature"),
        top_p=req.get("top_p"),
        reasoning_effort=req.get("reasoning_effort"),
    )
    async for ev in run_agent(agent_req):
        # Событие — заголовок фазы / трейс / мышление / кусок финального ответа.
        if isinstance(ev, Status):
            await responder.status(ev.text)
        elif isinstance(ev, Trace):
            await responder.trace(ev.text)
        elif isinstance(ev, Reasoning):
            await responder.reasoning(ev.text)
        elif isinstance(ev, Thinking):
            await responder.thinking(ev.text)
        elif isinstance(ev, ToolCall):
            await responder.tool(ev.name, ev.arguments, ev.result)
        elif isinstance(ev, Usage):
            await responder.usage(ev.tin, ev.tout, ev.estimated)
        elif isinstance(ev, Snapshot):
            await responder.snapshot(ev.label, ev.messages, ev.output, ev.tin, ev.tout, ev.estimated, ev.reasoning)
        else:
            await responder.token(ev)
    await responder.done()


async def on_prompt_get(_req: dict) -> dict:
    """Отдаёт текущий системный промпт фронту."""
    from openrouter import DEFAULT_REASONING_EFFORT
    return {"prompt": load_prompt(), "default_model": DEFAULT_MODEL,
            "reasoning_effort": DEFAULT_REASONING_EFFORT}


async def on_prompt_set(req: dict) -> dict:
    """Сохраняет новый системный промпт в файл рядом с рантаймом."""
    save_prompt(req.get("prompt", ""))
    return {"ok": True}


async def on_tools_list(_req: dict) -> dict:
    """Каталог инструментов: контракт и исходник каждого — для страницы /tools."""
    return {"tools": registry.catalog()}


async def on_tools_prompt(req: dict) -> dict:
    """Системный промпт ровно в том виде, в каком его увидит модель, плюс блоки.

    tools=None означало бы «все инструменты», поэтому пустой срез приходит
    пустым списком и остаётся пустым: агент без инструментов — это отдельный
    учебный случай (модель ≠ агент), а не ошибка запроса.
    """
    prompt, blocks = build_tools_system(
        names=req.get("tools"),
        overrides=req.get("overrides") or {},
        protocol=req.get("protocol") or "react",
    )
    return {"prompt": prompt, "blocks": blocks}


async def on_tools_call(req: dict) -> dict:
    """Ручной вызов инструмента — тот же execute(), что и в агентном цикле.

    Дополнительно отдаём, что раннер принял и что выбросил, и готовую строку
    наблюдения — ровно в том виде, в каком run_react кладёт её в диалог.
    """
    name = str(req.get("tool", ""))
    arguments = req.get("arguments", {})
    allowed = req.get("allowed")
    # allowed передаём и сюда: split_args сам знает, что проверка имени и среза
    # идёт раньше проверки аргументов, и до фильтрации аргументов execute()
    # в этих случаях просто не доходит — панель обязана показывать тот же порядок.
    accepted, dropped = registry.split_args(name, arguments, allowed)
    result = await registry.execute(name, arguments, allowed)
    result_dict = result.to_dict()
    observation = json.dumps(result_dict, ensure_ascii=False, default=str)
    return {
        **result_dict,
        "accepted": accepted,
        "dropped": dropped,
        "observation": f"Результат {name}: {observation}",
    }


async def on_tools_step(req: dict) -> dict:
    """Один такт цикла: вызов модели над контекстом, которым владеет страница."""
    return await run_single_step(
        messages=req.get("messages") or [],
        model=req.get("model") or DEFAULT_MODEL,
        temperature=req.get("temperature"),
        top_p=req.get("top_p"),
        reasoning_effort=req.get("reasoning_effort"),
        allowed=req.get("tools"),
    )


async def main() -> None:
    nc = await connect_with_retry(NATS_URL)
    print(f"agent connected to {NATS_URL}", flush=True)

    await serve_requests(nc, REQUESTS_SUBJECT, on_request)
    await serve_rpc(nc, PROMPT_GET_SUBJECT, on_prompt_get)
    await serve_rpc(nc, PROMPT_SET_SUBJECT, on_prompt_set)
    await serve_rpc(nc, TOOLS_LIST_SUBJECT, on_tools_list)
    await serve_rpc(nc, TOOLS_PROMPT_SUBJECT, on_tools_prompt)
    await serve_rpc(nc, TOOLS_CALL_SUBJECT, on_tools_call)
    await serve_rpc(nc, TOOLS_STEP_SUBJECT, on_tools_step)
    print(f"subscribed to '{REQUESTS_SUBJECT}', waiting for requests…", flush=True)

    while True:
        await asyncio.sleep(3600)


if __name__ == "__main__":
    asyncio.run(main())
