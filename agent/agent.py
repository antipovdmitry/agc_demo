"""
Агентная логика.

Здесь описано то, ЧТО делает агент, без упоминания NATS, конвертов и
стриминг-транспорта. Точка входа — run_agent(), диспетчер режимов:

  • llm          — обычный стриминг-чат, один вызов модели;
  • react        — цикл «модель решает → инструмент выполняется → наблюдение»;
  • plan_execute — модель один раз строит план, рантайм детерминированно его
                   выполняет, затем модель формирует финальный ответ.

Инструменты read-only и живут в tools/. Модель не вызывает их напрямую: на
служебных шагах она возвращает JSON-решение, а рантайм валидирует и выполняет.

Контракт наружу: на вход AgentRequest, на выход — асинхронный поток событий.
Событие — это либо str (кусок текста ответа), либо Status (служебная строка
статуса для UI). Транспорт (main.py) сам раскладывает их по token()/status().
"""

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import AsyncIterator

from openrouter import stream_chat
from run_log import RunLog
from stop_controller import StopController
from system_prompt import load_prompt
from tools import registry

# Жёсткие лимиты шагов — чтобы цикл не разрастался и демо оставалось предсказуемым.
MAX_REACT_STEPS = 3
MAX_PLAN_STEPS = 3


@dataclass
class AgentRequest:
    # Вся история диалога: [{"role": "user"|"assistant", "content": "..."}].
    messages: list[dict] = field(default_factory=list)
    model: str = ""
    mode: str = "llm"  # "llm" | "react" | "plan_execute"
    temperature: float | None = None
    top_p: float | None = None
    reasoning_effort: str | None = None


@dataclass
class Status:
    """Заголовок фазы для трейса (например, «ReAct · шаг 2/3»)."""

    text: str


@dataclass
class Trace:
    """Строка/блок трейса: вызов инструмента, его результат, план и т.п."""

    text: str


@dataclass
class Thinking:
    """Фрагмент content на служебном шаге (JSON-решение, не reasoning)."""

    text: str


@dataclass
class Reasoning:
    """Текст reasoning, который провайдер вернул отдельно от content."""

    text: str


@dataclass
class ToolCall:
    """Вызов инструмента и его результат — отдельным заметным блоком в UI."""

    name: str
    arguments: dict
    result: dict


@dataclass
class Usage:
    """Накопительный расход токенов за ход: вход (промпт) и выход (ответ).

    Во время стрима это живая оценка по длине текста, в конце каждого вызова
    модели — уточняется по точному usage от OpenRouter."""

    tin: int
    tout: int
    estimated: bool = True


@dataclass
class Snapshot:
    """Полный снимок одного вызова модели: что ушло (вход) и что пришло (выход).

    Делается ПОСЛЕ каждого вызова модели. messages — целиком контекст, который
    отправлен в модель (системный промпт + вся история + наблюдения инструментов);
    output — content модели, reasoning — отдельно возвращённый reasoning.
    tin/tout — usage провайдера либо оценка с estimated=True. На фронте собираются
    в список «контекст по шагам», который можно просматривать по одному снимку."""

    label: str
    messages: list[dict]
    output: str
    tin: int
    tout: int
    estimated: bool = True
    reasoning: str = ""


# Любое событие, которое отдаёт агент наружу. str — кусок финального ответа.
Event = str | Status | Trace | Thinking | Reasoning | ToolCall | Usage | Snapshot


def _est_tokens(text: str) -> int:
    """Грубая оценка числа токенов по длине текста (~4 символа на токен)."""
    return max(1, len(text) // 4)


async def _pump(
    convo: list[dict], req: "AgentRequest", totals: dict, *, as_thinking: bool, label: str = ""
):
    """Стримит ответ модели, обновляя счётчики токенов и отдавая Usage-события.

    Контент отдаётся как Thinking (служебные шаги) или как str-кусок финального
    ответа. Вход оцениваем сразу по длине промпта, выход — растёт по мере стрима,
    а как только придёт точный usage — оба значения уточняются до точных.

    По завершении вызова отдаёт Snapshot: полный контекст (что ушло в модель) и
    полный ответ модели за этот вызов — для панели «контекст по шагам»."""
    in_before, out_before = totals["in"], totals["out"]
    previously_estimated = totals.get("estimated", False)
    totals["in"] = in_before + _est_tokens(" ".join(m.get("content", "") for m in convo))
    yield Usage(totals["in"], totals["out"], True)
    out_chars = 0
    out_parts: list[str] = []
    reasoning_parts: list[str] = []
    measured = False

    def snapshot():
        return Snapshot(label, [dict(m) for m in convo], "".join(out_parts),
                        totals["in"] - in_before, totals["out"] - out_before,
                        not measured, "".join(reasoning_parts))

    try:
        async for ev in stream_chat(convo, req.model, req.temperature, req.top_p, req.reasoning_effort):
            if ev["type"] in {"delta", "reasoning"}:
                text = ev["text"]
                if ev["type"] == "reasoning":
                    reasoning_parts.append(text)
                    yield Reasoning(text)
                else:
                    out_parts.append(text)
                    yield Thinking(text) if as_thinking else text
                out_chars += len(text)
                if not measured:
                    totals["out"] = out_before + max(1, out_chars // 4)
                    yield Usage(totals["in"], totals["out"], True)
            elif ev["type"] == "usage":
                measured = True
                totals["in"] = in_before + ev["prompt_tokens"]
                totals["out"] = out_before + ev["completion_tokens"]
                yield Usage(totals["in"], totals["out"], previously_estimated)
    except Exception:
        yield snapshot()  # сохраняем диагностику и расход даже при пустом ответе
        raise
    totals["estimated"] = previously_estimated or not measured
    yield snapshot()


async def run_agent(req: AgentRequest) -> AsyncIterator[Event]:
    """Диспетчер режимов. По умолчанию — обычный llm, чтобы сохранить работу чата."""
    if req.mode == "react":
        async for ev in run_react(req):
            yield ev
    elif req.mode == "plan_execute":
        async for ev in run_plan_execute(req):
            yield ev
    else:
        async for ev in run_llm(req):
            yield ev


# --------------------------------------------------------------------------- #
# Режим llm — базовый: системный промпт + история + один вызов.
# --------------------------------------------------------------------------- #


async def run_llm(req: AgentRequest) -> AsyncIterator[Event]:
    """Прогоняет запрос через модель и отдаёт токены ответа по мере генерации."""
    yield Status("LLM: ожидаю ответ модели…")
    messages = build_messages(req)
    totals = {"in": 0, "out": 0}
    async for ev in _pump(messages, req, totals, as_thinking=False, label="LLM-вызов"):
        yield ev


def build_messages(req: AgentRequest) -> list[dict]:
    """Собирает список сообщений для LLM: системный промпт + история диалога."""
    system = _compose_system(
        "Текущий режим — обычный чат LLM. Инструменты и доступ к БД в этом режиме "
        "отсутствуют. Отвечай пользователю обычным текстом; не изображай вызовы "
        "инструментов. Если для ответа нужны данные репозитория, объясни, что "
        "нужно переключить режим на ReAct или Plan-Execute."
    )
    messages: list[dict] = []
    if system.strip():
        messages.append({"role": "system", "content": system})
    messages.extend(req.messages)
    return messages


# --------------------------------------------------------------------------- #
# Режим react — JSON-протокол вместо native tool calling.
# --------------------------------------------------------------------------- #

REACT_PROTOCOL = """\
Ты — агент с доступом к инструментам. У тебя есть доступ только к этим инструментам:
{tools}

На КАЖДОМ шаге верни РОВНО ОДИН JSON-объект и ничего больше — без markdown, без \
пояснений. Допустимы два варианта:

1) Вызов инструмента, если нужны данные:
{{"type": "tool_call", "tool": "имя_инструмента", "arguments": {{...}}}}

2) Финальный ответ пользователю, когда данных достаточно:
{{"type": "final", "answer": "текст ответа"}}

Результат инструмента придёт следующим сообщением в формате \
{{"ok": true|false, "data": ..., "error": ...}}. Не выдумывай данные — бери их \
только из результатов инструментов."""


async def run_react(req: AgentRequest) -> AsyncIterator[Event]:
    """ReAct: на каждом шаге модель решает — звать инструмент или дать ответ.

    Наружу отдаём максимум информации: рассуждения модели стримим по токенам,
    каждое решение/вызов инструмента/наблюдение — отдельным блоком трейса."""
    system, _ = build_tools_system(protocol="react")
    convo: list[dict] = [{"role": "system", "content": system}, *req.messages]
    totals = {"in": 0, "out": 0}
    # Контроллер живёт СНАРУЖИ цикла и создаётся заново на каждый прогон.
    # По умолчанию он ничего не останавливает — см. agent/stop_controller.py.
    controller = StopController()
    # Уникальный id прогона — по нему сшивается вся траектория (и трейс в UI,
    # и строки в БД). Журнал по умолчанию ничего не пишет: см. agent/run_log.py.
    run_id = str(uuid.uuid4())
    log = RunLog()
    seq = 0
    question = next(
        (m.get("content", "") for m in reversed(req.messages) if m.get("role") == "user"),
        "",
    )
    await log.start(run_id, mode=req.mode, model=req.model, question=question)
    try:
        yield Trace(f"run_id: {run_id}")

        for step in range(1, MAX_REACT_STEPS + 1):
            verdict = controller.before_step()
            if verdict.stop:
                yield Trace(f"⛔ остановлено контроллером — {verdict.reason}")
                seq += 1
                await log.step(run_id, seq, "stop", payload={"reason": verdict.reason})
                await log.finish(
                    run_id, status="stopped", stop_reason=verdict.reason,
                    tokens_in=totals["in"], tokens_out=totals["out"],
                )
                # Именно return, а не break: после break управление ушло бы в
                # постцикловый блок и сделало ещё один вызов модели — то есть
                # «остановка» стоила бы дороже, чем её отсутствие.
                return

            yield Status(f"ReAct · шаг {step}/{MAX_REACT_STEPS}: модель решает…")
            # Решение модели накапливаем для разбора, но не выводим целиком в UI —
            # наружу идёт только текущий счётчик токенов (Usage). Что именно сделано,
            # пользователь увидит в виде перечисления: статусы шагов + карточки инструментов.
            buf: list[str] = []
            call_verdict = None
            async for ev in _pump(
                convo, req, totals, as_thinking=True, label=f"ReAct шаг {step}/{MAX_REACT_STEPS}: решение"
            ):
                if isinstance(ev, Thinking):
                    buf.append(ev.text)
                else:
                    # Snapshot несёт точный расход именно этого вызова модели.
                    if isinstance(ev, Snapshot):
                        call_verdict = controller.after_call(ev.tin, ev.tout)
                    yield ev
            if call_verdict is not None and call_verdict.stop:
                yield Trace(f"⛔ остановлено контроллером — {call_verdict.reason}")
                seq += 1
                await log.step(run_id, seq, "stop", payload={"reason": call_verdict.reason})
                await log.finish(
                    run_id, status="stopped", stop_reason=call_verdict.reason,
                    tokens_in=totals["in"], tokens_out=totals["out"],
                )
                # Именно return, а не break: после break управление ушло бы в
                # постцикловый блок и сделало ещё один вызов модели — то есть
                # «остановка» стоила бы дороже, чем её отсутствие.
                return

            raw = "".join(buf)
            seq += 1
            await log.step(run_id, seq, "decision", payload={"raw": raw})
            decision = _parse_json(raw)

            # Не распознали JSON — значит это обычная проза. Её безопасно отдать как
            # финальный ответ (это не утечка сырых данных, а человеческий текст).
            if decision is None:
                yield Trace("✓ модель ответила обычным текстом — финальный ответ.")
                await log.finish(
                    run_id, status="done", answer=raw,
                    tokens_in=totals["in"], tokens_out=totals["out"],
                )
                yield raw
                return

            if decision.get("type") == "final":
                value = decision.get("answer", "")
                answer = value.strip() if isinstance(value, str) else ""
                # Защита: слабая модель иногда помещает в answer сырой JSON (карточку
                # репозитория, результат инструмента) вместо обычного текста.
                # Такое наружу не пропускаем — просим переформулировать обычным текстом.
                if not answer or _looks_like_json(answer):
                    yield Trace("⚠ финальный ответ выглядит как сырой JSON — прошу переформулировать.")
                    convo.append({"role": "assistant", "content": raw})
                    convo.append(
                        {"role": "user", "content": "Не отдавай сырой JSON. Сформулируй финальный ответ обычным человеческим текстом по-русски на основе уже полученных результатов инструментов."}
                    )
                    continue
                yield Trace("✓ модель решила, что данных достаточно — финальный ответ.")
                seq += 1
                await log.step(run_id, seq, "final", payload={"answer": answer})
                await log.finish(
                    run_id, status="done", answer=answer,
                    tokens_in=totals["in"], tokens_out=totals["out"],
                )
                yield answer
                return

            if decision.get("type") == "tool_call":
                tool = str(decision.get("tool", ""))
                arguments = decision.get("arguments", {})

                tool_verdict = controller.before_tool(tool, arguments)
                if tool_verdict.stop:
                    yield Trace(f"⛔ остановлено контроллером — {tool_verdict.reason}")
                    seq += 1
                    await log.step(run_id, seq, "stop", payload={"reason": tool_verdict.reason})
                    await log.finish(
                        run_id, status="stopped", stop_reason=tool_verdict.reason,
                        tokens_in=totals["in"], tokens_out=totals["out"],
                    )
                    # Именно return, а не break: после break управление ушло бы в
                    # постцикловый блок и сделало ещё один вызов модели — то есть
                    # «остановка» стоила бы дороже, чем её отсутствие.
                    return

                yield Status(f"ReAct · шаг {step}/{MAX_REACT_STEPS}: выполняю {tool}…")
                seq += 1
                await log.step(run_id, seq, "tool_call", tool=tool, payload=arguments)
                result = await registry.execute(tool, arguments)
                result_dict = result.to_dict()
                seq += 1
                await log.step(run_id, seq, "observation", tool=tool, payload=result_dict)
                yield ToolCall(name=tool, arguments=arguments, result=result_dict)
                observation = json.dumps(result_dict, ensure_ascii=False, default=str)
                # Добавляем в диалог решение модели и наблюдение — как новый ход.
                convo.append({"role": "assistant", "content": raw})
                convo.append({"role": "user", "content": f"Результат {tool}: {observation}"})
                continue

            # Неизвестный тип решения — просим переформулировать через наблюдение.
            yield Trace("⚠ неизвестный type в решении — прошу модель переформулировать.")
            convo.append({"role": "assistant", "content": raw})
            convo.append(
                {"role": "user", "content": 'Неизвестный type. Верни {"type": "final", ...} или {"type": "tool_call", ...}.'}
            )

        # Финал — тоже платный вызов. Контроллер проверяет его ДО запроса.
        verdict = controller.before_step()
        if verdict.stop:
            yield Trace(f"⛔ остановлено контроллером — {verdict.reason}")
            await log.step(run_id, seq + 1, "stop", payload={"reason": verdict.reason})
            await log.finish(run_id, status="stopped", stop_reason=verdict.reason,
                             tokens_in=totals["in"], tokens_out=totals["out"])
            return
        yield Status("ReAct: шаги исчерпаны — формирую ответ по собранным данным…")
        # Убираем требование JSON из system: оно конфликтовало с просьбой о прозе.
        convo[0] = {"role": "system", "content": _compose_system(
            "Инструменты больше недоступны. Дай финальный ответ обычным текстом "
            "по уже собранным наблюдениям. Не выдумывай отсутствующие данные."
        )}
        convo.append({"role": "user", "content": "Шаги закончились. Ответь по собранным данным."})
        answer = ""
        async for ev in _pump(convo, req, totals, as_thinking=False, label="ReAct: финал по собранным данным"):
            if isinstance(ev, str):
                answer += ev
            if isinstance(ev, Snapshot):
                verdict = controller.after_call(ev.tin, ev.tout)
            yield ev
        if verdict.stop:
            yield Trace(f"⛔ остановлено контроллером — {verdict.reason}")
            await log.step(run_id, seq + 1, "stop", payload={"reason": verdict.reason})
        else:
            await log.step(run_id, seq + 1, "final", payload={"answer": answer})
        await log.finish(
            run_id, status="stopped" if verdict.stop else "done", answer=answer,
            stop_reason=verdict.reason if verdict.stop else "max_steps",
            tokens_in=totals["in"], tokens_out=totals["out"],
        )
    except asyncio.CancelledError:
        await log.finish(run_id, status="stopped", stop_reason="cancelled",
                         tokens_in=totals["in"], tokens_out=totals["out"])
        raise
    except Exception as e:
        await log.finish(run_id, status="failed", stop_reason=f"{type(e).__name__}: {e}",
                         tokens_in=totals["in"], tokens_out=totals["out"])
        raise


# --------------------------------------------------------------------------- #
# Режим plan_execute — один план, детерминированное исполнение, финальный ответ.
# --------------------------------------------------------------------------- #

PLAN_PROTOCOL = """\
Ты — планировщик с доступом к инструментам. Доступны только эти инструменты:
{tools}

Составь план из не более чем {max_steps} шагов, чтобы ответить на запрос \
пользователя. Верни РОВНО ОДИН JSON-объект и ничего больше — без markdown:
{{"steps": [{{"goal": "что узнаём", "tool": "имя_инструмента", "arguments": {{...}}}}]}}

Если инструменты не нужны, верни {{"steps": []}}."""


async def run_plan_execute(req: AgentRequest) -> AsyncIterator[Event]:
    """Plan-Execute: модель строит план, рантайм выполняет его без её участия."""
    planner_system, _ = build_tools_system(protocol="plan")
    totals = {"in": 0, "out": 0}
    yield Status("Plan-Execute: составляю план…")
    # План накапливаем для разбора, но не выводим целиком — ниже отдадим его
    # перечислением шагов (Trace «📋 план») и карточками выполненных инструментов.
    buf: list[str] = []
    async for ev in _pump(
        [{"role": "system", "content": planner_system}, *req.messages],
        req,
        totals,
        as_thinking=True,
        label="Plan: планировщик",
    ):
        if isinstance(ev, Thinking):
            buf.append(ev.text)
        else:
            yield ev
    raw = "".join(buf)
    plan = _parse_json(raw)
    if plan is None or not isinstance(plan.get("steps"), list):
        raise ValueError("Модель не вернула план {steps: [...]}; выполнение отменено")
    steps = plan["steps"]
    if any(not isinstance(step, dict) or not isinstance(step.get("tool"), str) for step in steps):
        raise ValueError("В плане есть некорректный шаг; выполнение отменено")
    steps = steps[:MAX_PLAN_STEPS]
    yield Trace(
        f"📋 план ({len(steps)} шаг(ов)): "
        + json.dumps(steps, ensure_ascii=False, default=str)
    )

    # Детерминированно выполняем шаги — модель тут уже ничего не выбирает.
    observations: list[dict] = []
    for i, step in enumerate(steps, start=1):
        tool = str(step.get("tool", "")) if isinstance(step, dict) else ""
        arguments = step.get("arguments", {})
        yield Status(f"Plan-Execute · шаг {i}/{len(steps)}: {tool}…")
        result = await registry.execute(tool, arguments)
        result_dict = result.to_dict()
        yield ToolCall(name=tool, arguments=arguments, result=result_dict)
        observations.append(
            {"tool": tool, "arguments": arguments, "result": result_dict}
        )

    # Финальный вызов: задача + план + результаты → ответ (стримом).
    yield Status("Plan-Execute: формирую ответ по собранным данным…")
    summary = json.dumps(
        {"plan": steps, "observations": observations},
        ensure_ascii=False,
        default=str,
    )
    final_system = _compose_system(
        "Ответь пользователю обычным текстом, опираясь ТОЛЬКО на результаты "
        "инструментов ниже. Не выдумывай данные.\n\n" + summary
    )
    async for ev in _pump(
        [{"role": "system", "content": final_system}, *req.messages],
        req,
        totals,
        as_thinking=False,
        label="Plan: финальный ответ",
    ):
        yield ev


# --------------------------------------------------------------------------- #
# Вспомогательное.
# --------------------------------------------------------------------------- #


def _looks_like_json(text: str) -> bool:
    """True, если текст — это структурированный JSON (объект/массив), а не проза.

    Нужно, чтобы распознать случай, когда слабая модель помещает в финальный ответ
    сырой результат инструмента (карточку репозитория и т.п.) вместо обычного
    текста. Простые скаляры («12», «openclaw») остаются текстом."""
    s = text.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1] if "\n" in s else s
        s = s.rsplit("```", 1)[0].strip()
    if not (s.startswith("{") or s.startswith("[")):
        return False
    try:
        return isinstance(json.loads(s), (dict, list))
    except json.JSONDecodeError:
        return False


def _compose_system(protocol: str) -> str:
    """Склеивает пользовательский системный промпт с протоколом режима."""
    user_prompt = load_prompt().strip()
    return f"{user_prompt}\n\n{protocol}" if user_prompt else protocol


def build_tools_system(
    names: list[str] | None = None,
    overrides: dict[str, str] | None = None,
    protocol: str = "react",
) -> tuple[str, list[dict]]:
    """Собирает системный промпт режима с инструментами и разбирает его на блоки.

    Возвращает (prompt, blocks). prompt — ровно то, что уйдёт модели. blocks —
    тот же текст, разложенный по смыслу: пользовательский промпт, протокол
    режима и описание инструментов. По ним полигон /tools показывает, во что
    обходится каждая часть контекста и насколько дорожает вызов от каждого
    включённого тула.

    Одна и та же функция обслуживает и полигон, и режимы агента — иначе на
    странице показывался бы не тот промпт, который реально уходит в чате.
    """
    user_prompt = load_prompt().strip()
    tools = registry.tools_description(names, overrides)
    template = REACT_PROTOCOL if protocol == "react" else PLAN_PROTOCOL
    # У PLAN_PROTOCOL два плейсхолдера, у REACT_PROTOCOL один — лишний
    # именованный аргумент format() просто игнорирует.
    filled = template.format(tools=tools, max_steps=MAX_PLAN_STEPS)
    prompt = f"{user_prompt}\n\n{filled}" if user_prompt else filled

    blocks: list[dict] = []
    if user_prompt:
        blocks.append({"kind": "user_prompt", "text": user_prompt})
    # Протокол меряем без списка тулов, чтобы их цена была видна отдельной строкой.
    blocks.append(
        {"kind": "protocol", "text": template.format(tools="", max_steps=MAX_PLAN_STEPS)}
    )
    blocks.append({"kind": "tools", "text": tools})
    for block in blocks:
        block["tokens"] = _est_tokens(block["text"])
    return prompt, blocks


async def run_single_step(
    messages: list[dict],
    model: str,
    temperature: float | None = None,
    top_p: float | None = None,
    allowed: list[str] | None = None,
    reasoning_effort: str | None = None,
) -> dict:
    """Ровно один вызов модели над готовым контекстом — такт цикла без цикла.

    Контекстом здесь владеет вызывающая сторона (страница /tools), поэтому тут
    нет ни истории, ни счётчика шагов: пришли сообщения — вернули решение модели
    и то, что с этим решением сделает раннер.

    Отдаём и сырой ответ, и разбор: на полигоне видно, что модель вернула на
    самом деле и справился ли _parse_json — это и есть замер сбоев формата из
    домашки урока 2.
    """
    out_parts: list[str] = []
    reasoning_parts: list[str] = []
    tin = _est_tokens(" ".join(m.get("content", "") for m in messages))
    tout = 0
    estimated = True
    async for ev in stream_chat(messages, model, temperature, top_p, reasoning_effort):
        if ev["type"] == "delta":
            out_parts.append(ev["text"])
        elif ev["type"] == "reasoning":
            reasoning_parts.append(ev["text"])
        elif ev["type"] == "usage":
            estimated = False
            tin, tout = ev["prompt_tokens"], ev["completion_tokens"]

    raw = "".join(out_parts)
    if estimated:
        tout = _est_tokens(raw + "".join(reasoning_parts))
    decision = _parse_json(raw)
    kind = str(decision.get("type", "")) if decision else ""

    check = None
    if kind == "tool_call":
        name = str(decision.get("tool", ""))
        # allowed идёт в split_args тем же списком, что и в execute(): для
        # неизвестного тула или тула вне среза этого агента execute() до
        # фильтрации аргументов вообще не доходит — панель не должна показывать
        # «принято», которого не было.
        accepted, dropped = registry.split_args(
            name, decision.get("arguments", {}), allowed
        )
        check = {
            "tool": name,
            "known": name in registry.TOOLS,
            # Показать инструмент в промпте и разрешить его вызывать — две
            # РАЗНЫЕ вещи, и вторая проверяется кодом (см. registry.execute).
            "allowed": allowed is None or name in allowed,
            "accepted": accepted,
            "dropped": dropped,
        }

    return {
        "raw": raw,
        "reasoning": "".join(reasoning_parts),
        "estimated": estimated,
        "decision": decision,
        "parse_ok": decision is not None,
        "kind": kind,
        "check": check,
        "tin": tin,
        "tout": tout,
    }


def _parse_json(text: str) -> dict | None:
    """Извлекает JSON-объект из ответа модели (допускает ```json-обёртки и посторонний текст).

    Возвращает None, если распарсить не удалось — вызывающий код решает, что
    делать (обычно — трактовать ответ как финальный текст)."""
    if not text:
        return None
    s = text.strip()
    # Снимаем markdown-ограждение ```json ... ```.
    if s.startswith("```"):
        s = s.split("\n", 1)[-1] if "\n" in s else s
        s = s.rsplit("```", 1)[0]
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        pass
    # Фолбэк: берём первый сбалансированный {...} в тексте.
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end > start:
        try:
            obj = json.loads(s[start : end + 1])
            return obj if isinstance(obj, dict) else None
        except json.JSONDecodeError:
            return None
    return None
