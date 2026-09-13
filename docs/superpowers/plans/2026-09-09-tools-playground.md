# Полигон инструментов `/tools` — план реализации

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Собрать страницу `/tools` — полигон, на котором цикл «набор тулов → системный промпт → решение модели → валидация раннером → исполнение → наблюдение в контексте» разобран на такты и каждый такт запускается отдельной кнопкой.

**Architecture:** Реестр инструментов знает только Python-агент, и HTTP у него нет — поэтому четыре новых NATS RPC (`agent.tools.list|prompt|call|step`) по образцу существующих `agent.system_prompt.get/set`, тонкий прокси на Fastify и React-страница, которая сама владеет лентой контекста. Агент состояния страницы не держит: срез тулов и подмены описаний едут в каждом запросе.

**Tech Stack:** Python 3.12 + nats-py + asyncpg (агент), Fastify + nats.js (бекенд), React 18 + TypeScript + Vite (фронт), всё в Docker Compose.

**Spec:** `docs/superpowers/specs/2026-09-09-tools-playground-design.md`

## Global Constraints

- **Язык кода и комментариев — русский**, как во всём репозитории. Комментарий объясняет *зачем*, а не *что*: код читают ученики курса.
- **Тестового фреймворка в репозитории нет** — ни pytest, ни vitest, и заводить его этот план не должен (решение зафиксировано в спеке). Вместо теста каждая задача содержит **исполняемую проверку**: команда, ожидаемый вывод, и до её прохождения задача не считается сделанной. Проверка — это не «посмотреть глазами», а команда с предсказуемым результатом.
- **Формат `params` в реестре не меняется**: строки вида `"limit:int=10"` уходят модели в промпт и разбираются на уроке 2. Их можно только читать.
- **Реестр в памяти агента не мутируется.** Срез тулов (`tools`) и подмены описаний (`overrides`) — параметры запроса, а не глобальное состояние.
- **Правило фильтрации аргументов ровно одно** — функция `registry.split_args`. И `execute()`, и панель раннера в UI пользуются ей же.
- **Оценка токенов на фронте** — та же формула, что в `agent/agent.py::_est_tokens` (`len // 4`), и она везде помечена `~`.
- После правок в `agent/` нужен `docker compose restart agent`, после правок `backend/src/` обычно ничего (`tsx watch`), после `frontend/src/` — ничего (HMR).
- Коммит после каждой задачи, сообщение по-русски, в стиле существующих (`Урок №3 - память: ...`).

## Перед началом

Стенд должен быть поднят (`docker compose up --build`), на `/db` выкачаны данные
с GitHub — иначе тулы вернут пустые списки и проверки задач 5–6 не покажут
ничего осмысленного. В `.env` нужен `OPENROUTER_API_KEY`: без него проверяются
все задачи, кроме тактов модели (задачи 4, 10, 11).

---

### Task 1: Реестр — разбор параметров, фильтр аргументов, каталог

**Files:**
- Modify: `agent/tools/registry.py`

**Interfaces:**
- Consumes: `TOOLS`, `Tool` (уже есть в файле).
- Produces:
  - `parse_param(spec: str) -> dict` → `{"name": str, "type": str, "default": str}`
  - `split_args(name: str, arguments: dict | None) -> tuple[dict, dict]` → `(accepted, dropped)`
  - `catalog() -> list[dict]` → элементы `{name, description, params, signature, doc, file, line, source}`
  - `tools_description(names: list[str] | None = None, overrides: dict[str, str] | None = None) -> str`

- [ ] **Step 1: Добавить импорты и корень каталога агента**

В начало `agent/tools/registry.py`, после существующих импортов:

```python
import inspect
from pathlib import Path

# Каталог agent/ — чтобы отдавать путь к файлу тула относительно него,
# а не абсолютный путь внутри контейнера.
_AGENT_DIR = Path(__file__).resolve().parent.parent
```

- [ ] **Step 2: Вынести подпись тула и научить `tools_description` подменам**

Заменить существующую функцию `tools_description` целиком на:

```python
def _signature(tool: Tool) -> str:
    """Как инструмент выглядит в промпте: имя и параметры."""
    return f"{tool.name}({', '.join(tool.params.values())})"


def tools_description(
    names: list[str] | None = None, overrides: dict[str, str] | None = None
) -> str:
    """Человекочитаемый список инструментов для вставки в системный промпт.

    names=None — все инструменты (обычный одиночный агент). Список имён —
    только они: так одному агенту показывают лишь его срез реестра. На этом
    и держится «изоляция» из урока 5 — у каждого агента свой набор тулов, и
    ничего, кроме этого списка, он в промпте не видит.

    overrides — временная подмена описаний (страница /tools). Реестр при этом
    НЕ меняется: описание живёт ровно один запрос. Так на полигоне видно, что
    выбор инструмента делает текст description, — и при этом эксперимент никому
    не остаётся в наследство.
    """
    selected = TOOLS.values() if names is None else [
        TOOLS[n] for n in names if n in TOOLS
    ]
    over = overrides or {}
    lines = []
    for tool in selected:
        description = over.get(tool.name, tool.description)
        lines.append(f"- {_signature(tool)} — {description}")
    return "\n".join(lines)
```

- [ ] **Step 3: Добавить `parse_param`, `split_args` и `catalog`**

Дописать в конец `agent/tools/registry.py`:

```python
def parse_param(spec: str) -> dict:
    """Разбирает описание параметра `"limit:int=10"` на поля для формы в UI.

    Формат намеренно остаётся строкой: он уходит модели в промпт как есть и
    разбирается на уроке 2. Здесь мы его только читаем.
    """
    name, _, rest = spec.partition(":")
    type_, _, default = rest.partition("=")
    return {
        "name": name.strip(),
        "type": (type_ or "str").strip(),
        "default": default.strip(),
    }


def split_args(name: str, arguments: dict | None) -> tuple[dict, dict]:
    """Делит аргументы на принятые и отброшенные — ровно то, что делает execute().

    Отдельной функцией, чтобы полигон показывал не догадку фронта, а то самое
    правило, по которому аргументы фильтруются на самом деле. Неизвестный тул —
    отбрасываем всё: проверка имени в execute() идёт раньше проверки аргументов.
    """
    args = arguments if isinstance(arguments, dict) else {}
    tool = TOOLS.get(name)
    if tool is None:
        return {}, dict(args)
    accepted = {k: v for k, v in args.items() if k in tool.params}
    dropped = {k: v for k, v in args.items() if k not in tool.params}
    return accepted, dropped


def catalog() -> list[dict]:
    """Полное описание реестра для страницы /tools: контракт плюс исходник тула.

    Исходник берём интроспекцией у самой функции, а не из отдельного файла с
    текстами: так на странице всегда лежит код, который реально выполнится,
    включая тулы, дописанные учеником в домашках уроков 2 и 3.
    """
    items = []
    for tool in TOOLS.values():
        try:
            source = inspect.getsource(tool.fn)
            line = inspect.getsourcelines(tool.fn)[1]
            path = Path(inspect.getsourcefile(tool.fn) or "")
            file = str(path.relative_to(_AGENT_DIR))
        except (OSError, TypeError, ValueError):
            # Тул, собранный динамически, исходника не имеет — это не повод
            # ронять весь каталог.
            source, line, file = "", 0, ""
        items.append(
            {
                "name": tool.name,
                "description": tool.description,
                "params": [parse_param(spec) for spec in tool.params.values()],
                "signature": _signature(tool),
                "doc": inspect.getdoc(tool.fn) or "",
                "file": file,
                "line": line,
                "source": source,
            }
        )
    return items
```

- [ ] **Step 4: Переключить `execute` на общее правило**

В функции `execute` заменить строку

```python
    safe_args = {k: v for k, v in args.items() if k in tool.params}
```

на

```python
    # Правило фильтрации ровно одно и живёт в split_args — тем же правилом
    # полигон /tools показывает, что раннер принял, а что выбросил.
    safe_args, _ = split_args(name, args)
```

- [ ] **Step 5: Проверка**

```bash
docker compose restart agent && sleep 3
docker compose exec -T agent python -c "
from tools import registry
assert registry.parse_param('limit:int=10') == {'name':'limit','type':'int','default':'10'}
assert registry.parse_param('query:str') == {'name':'query','type':'str','default':''}
assert registry.split_args('pg_list_issues', {'limit': 5, 'foo': 1}) == ({'limit':5}, {'foo':1})
assert registry.split_args('нет_такого', {'a': 1}) == ({}, {'a':1})
cat = registry.catalog()
assert len(cat) == len(registry.TOOLS)
one = [t for t in cat if t['name']=='pg_list_issues'][0]
assert one['file'] == 'tools/postgres.py' and one['line'] > 0
assert 'async def pg_list_issues' in one['source']
assert one['signature'] == 'pg_list_issues(limit:int=10, offset:int=0)'
d = registry.tools_description(['pg_get_repo'], {'pg_get_repo': 'ПОДМЕНА'})
assert d == '- pg_get_repo() — ПОДМЕНА', d
assert 'pg_list_issues' in registry.tools_description()
print('OK')
"
```

Ожидается: `OK`. Любой `AssertionError` — задача не сделана.

- [ ] **Step 6: Коммит**

```bash
git add agent/tools/registry.py
git commit -m "Полигон тулов: каталог реестра, разбор params, общее правило фильтрации аргументов"
```

---

### Task 2: Ключ OpenRouter читается лениво

**Files:**
- Modify: `agent/openrouter.py`

**Interfaces:**
- Produces: `_headers() -> dict` (внутренняя), поведение: `RuntimeError` при пустом ключе в момент вызова, а не на импорте модуля.

Зачем: сейчас `os.environ["OPENROUTER_API_KEY"]` на импорте роняет весь контейнер агента. Полигон `/tools` в ручном режиме модель не трогает вовсе — реестр, исходники и вызовы тулов обязаны работать без ключа.

- [ ] **Step 1: Заменить константу и заголовки на функцию**

Заменить в `agent/openrouter.py` блок

```python
OPENROUTER_API_KEY = os.environ["OPENROUTER_API_KEY"]
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

_HEADERS = {
    "Authorization": f"Bearer {OPENROUTER_API_KEY}",
    "Content-Type": "application/json",
    # Эти два заголовка OpenRouter рекомендует, но не требует.
    "HTTP-Referer": "http://localhost:5173",
    # Только ASCII/Latin-1: значение HTTP-заголовка — кириллица здесь приведёт
    # к UnicodeEncodeError. Это лишь метка в аналитике OpenRouter.
    "X-Title": "Course Demo",
}
```

на

```python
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
            "Положи ключ в .env и перезапусти агента."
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
```

- [ ] **Step 2: Заменить оба использования `_HEADERS`**

В `stream_chat`:

```python
        async with client.stream(
            "POST", OPENROUTER_URL, headers=_headers(), json=payload
        ) as resp:
```

В `complete_chat`:

```python
        resp = await client.post(OPENROUTER_URL, headers=_headers(), json=payload)
```

- [ ] **Step 3: Проверка — агент жив без ключа**

```bash
docker compose exec -T -e OPENROUTER_API_KEY= agent python -c "
import openrouter
print('импорт без ключа: OK')
try:
    openrouter._headers()
except RuntimeError as e:
    print('вызов без ключа даёт понятную ошибку: OK')
else:
    raise SystemExit('ОШИБКА: _headers() не ругнулся на пустой ключ')
"
grep -c '_HEADERS' agent/openrouter.py
```

Ожидается: две строки `OK` и `0` от `grep` (упоминаний `_HEADERS` не осталось).

- [ ] **Step 4: Проверка — чат не сломался**

```bash
docker compose restart agent && sleep 3
curl -s -N -X POST localhost:8080/api/chat -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"скажи слово тест"}],"mode":"llm"}' | head -5
```

Ожидается: SSE-строки `data: {"type":"token",...}`, а не `{"type":"error"}`.

- [ ] **Step 5: Коммит**

```bash
git add agent/openrouter.py
git commit -m "Полигон тулов: ключ OpenRouter читается лениво, агент поднимается без него"
```

---

### Task 3: Сборка системного промпта из среза тулов

**Files:**
- Modify: `agent/agent.py`

**Interfaces:**
- Consumes: `registry.tools_description(names, overrides)` (Task 1), `REACT_PROTOCOL`, `PLAN_PROTOCOL`, `MAX_PLAN_STEPS`, `load_prompt`, `_est_tokens` — всё уже в файле.
- Produces: `build_tools_system(names=None, overrides=None, protocol="react") -> tuple[str, list[dict]]`, где второй элемент — `[{"kind": "user_prompt"|"protocol"|"tools", "text": str, "tokens": int}]`.

Зачем блоки: страница показывает цену каждой части контекста отдельно — это тезис урока 2 «не существует промпта, существует контекст, собранный из блоков».

- [ ] **Step 1: Добавить функцию сборки**

Дописать в `agent/agent.py` сразу после `_compose_system` (в разделе «Вспомогательное»):

```python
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
```

- [ ] **Step 2: Переключить `run_react` на общую сборку**

В `run_react` заменить строку

```python
    system = _compose_system(REACT_PROTOCOL.format(tools=registry.tools_description()))
```

на

```python
    system, _ = build_tools_system(protocol="react")
```

- [ ] **Step 3: Переключить `run_plan_execute` на общую сборку**

В `run_plan_execute` заменить блок

```python
    planner_system = _compose_system(
        PLAN_PROTOCOL.format(
            tools=registry.tools_description(), max_steps=MAX_PLAN_STEPS
        )
    )
```

на

```python
    planner_system, _ = build_tools_system(protocol="plan")
```

`_compose_system` остаётся в файле: им собирается финальный системный промпт Plan-Execute (с результатами инструментов), где никакого протокола и списка тулов нет.

- [ ] **Step 4: Проверка — промпт не изменился ни на символ**

```bash
docker compose restart agent && sleep 3
docker compose exec -T agent python -c "
import agent
from tools import registry
# Старая склейка, как было до правки:
old_react = agent._compose_system(agent.REACT_PROTOCOL.format(tools=registry.tools_description()))
old_plan = agent._compose_system(agent.PLAN_PROTOCOL.format(tools=registry.tools_description(), max_steps=agent.MAX_PLAN_STEPS))
new_react, blocks = agent.build_tools_system(protocol='react')
new_plan, _ = agent.build_tools_system(protocol='plan')
assert new_react == old_react, 'ReAct-промпт разъехался'
assert new_plan == old_plan, 'Plan-промпт разъехался'
kinds = [b['kind'] for b in blocks]
assert kinds[-2:] == ['protocol', 'tools'], kinds
assert all(b['tokens'] > 0 for b in blocks if b['text'])
one, _ = agent.build_tools_system(['pg_get_repo'], {'pg_get_repo': 'ПОДМЕНА'})
assert 'ПОДМЕНА' in one and 'pg_list_issues' not in one
empty, eb = agent.build_tools_system([])
assert 'pg_' not in empty.split('инструментам:')[-1].split('На КАЖДОМ')[0]
print('OK')
"
```

Ожидается: `OK`.

- [ ] **Step 5: Проверка — ReAct в чате по-прежнему зовёт тул**

```bash
curl -s -N -X POST localhost:8080/api/chat -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"сколько открытых issues?"}],"mode":"react"}' \
  | grep -m1 '"type":"tool"'
```

Ожидается: строка с `"type":"tool"` и именем тула.

- [ ] **Step 6: Коммит**

```bash
git add agent/agent.py
git commit -m "Полигон тулов: общая сборка системного промпта с разбивкой на блоки"
```

---

### Task 4: Один такт модели

**Files:**
- Modify: `agent/agent.py`

**Interfaces:**
- Consumes: `stream_chat`, `_parse_json`, `registry.split_args` (Task 1), `registry.TOOLS`.
- Produces: `run_single_step(messages, model, temperature=None, top_p=None, allowed=None) -> dict` с ключами `{"raw": str, "decision": dict | None, "parse_ok": bool, "kind": str, "check": dict | None, "tin": int, "tout": int}`; `check` — `{"tool", "known", "allowed", "accepted", "dropped"}` или `None`, если решение не про вызов инструмента.

- [ ] **Step 1: Добавить функцию**

Дописать в `agent/agent.py` после `build_tools_system`:

```python
async def run_single_step(
    messages: list[dict],
    model: str,
    temperature: float | None = None,
    top_p: float | None = None,
    allowed: list[str] | None = None,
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
    tin = tout = 0
    async for ev in stream_chat(messages, model, temperature, top_p):
        if ev["type"] == "delta":
            out_parts.append(ev["text"])
        elif ev["type"] == "usage":
            tin, tout = ev["prompt_tokens"], ev["completion_tokens"]

    raw = "".join(out_parts)
    decision = _parse_json(raw)
    kind = str(decision.get("type", "")) if decision else ""

    check = None
    if kind == "tool_call":
        name = str(decision.get("tool", ""))
        accepted, dropped = registry.split_args(name, decision.get("arguments") or {})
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
        "decision": decision,
        "parse_ok": decision is not None,
        "kind": kind,
        "check": check,
        "tin": tin,
        "tout": tout,
    }
```

- [ ] **Step 2: Проверка**

```bash
docker compose restart agent && sleep 3
docker compose exec -T agent python -c "
import asyncio, agent, os
system, _ = agent.build_tools_system(['pg_list_issues'])
msgs = [{'role':'system','content':system},{'role':'user','content':'сколько открытых issues?'}]
r = asyncio.run(agent.run_single_step(msgs, os.environ.get('DEFAULT_MODEL','deepseek/deepseek-v4-flash-0731'), allowed=['pg_list_issues']))
print('raw:', r['raw'][:200])
assert set(r) == {'raw','decision','parse_ok','kind','check','tin','tout'}, set(r)
assert r['tin'] > 0 and r['tout'] > 0, 'нет usage'
if r['kind'] == 'tool_call':
    assert r['check'] and r['check']['known'] and r['check']['allowed']
print('OK')
"
```

Ожидается: печать сырого ответа модели и `OK`. Если ответ не JSON — это допустимо (`parse_ok=False`), проверка всё равно должна пройти: она про форму результата, а не про поведение модели.

- [ ] **Step 3: Проверка среза — тул вне набора помечен как запрещённый**

```bash
docker compose exec -T agent python -c "
import asyncio, agent
r = asyncio.run(agent.run_single_step(
    [{'role':'user','content':'верни РОВНО такой JSON и ничего больше: {\"type\":\"tool_call\",\"tool\":\"pg_get_repo\",\"arguments\":{}}'}],
    'deepseek/deepseek-v4-flash-0731', temperature=0, allowed=['pg_list_issues']))
print(r['kind'], r['check'])
assert r['check'] is None or r['check']['allowed'] is False
print('OK')
"
```

Ожидается: `OK` (модель попросила `pg_get_repo`, а он вне среза — `allowed: False`).

- [ ] **Step 4: Коммит**

```bash
git add agent/agent.py
git commit -m "Полигон тулов: один такт модели над готовым контекстом"
```

---

### Task 5: RPC-хендлеры агента

**Files:**
- Modify: `agent/main.py`

**Interfaces:**
- Consumes: `registry.catalog`, `registry.split_args`, `registry.execute` (Task 1), `build_tools_system` (Task 3), `run_single_step` (Task 4), `serve_rpc` (уже есть).
- Produces: четыре NATS-сабжекта — `agent.tools.list`, `agent.tools.prompt`, `agent.tools.call`, `agent.tools.step`.

- [ ] **Step 1: Импорты и сабжекты**

В `agent/main.py` добавить в импорт из `agent` функции `build_tools_system` и `run_single_step`, а также сверху `import json` и `from tools import registry`. Рядом с существующими константами сабжектов добавить:

```python
TOOLS_LIST_SUBJECT = "agent.tools.list"
TOOLS_PROMPT_SUBJECT = "agent.tools.prompt"
TOOLS_CALL_SUBJECT = "agent.tools.call"
TOOLS_STEP_SUBJECT = "agent.tools.step"
```

- [ ] **Step 2: Хендлеры**

Дописать после `on_prompt_set`:

```python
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
    arguments = req.get("arguments") or {}
    accepted, dropped = registry.split_args(name, arguments)
    result = await registry.execute(name, arguments, req.get("allowed"))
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
        allowed=req.get("tools"),
    )
```

- [ ] **Step 3: Подписки**

В `main()` после существующих `serve_rpc`:

```python
    await serve_rpc(nc, TOOLS_LIST_SUBJECT, on_tools_list)
    await serve_rpc(nc, TOOLS_PROMPT_SUBJECT, on_tools_prompt)
    await serve_rpc(nc, TOOLS_CALL_SUBJECT, on_tools_call)
    await serve_rpc(nc, TOOLS_STEP_SUBJECT, on_tools_step)
```

- [ ] **Step 4: Проверка по шине**

```bash
docker compose restart agent && sleep 4
docker compose exec -T agent python -c "
import asyncio, json
from nats.aio.client import Client as NATS

async def main():
    nc = NATS(); await nc.connect(servers=['nats://nats:4222'])
    async def rpc(subj, payload, timeout=30):
        m = await nc.request(subj, json.dumps(payload).encode(), timeout=timeout)
        return json.loads(m.data.decode())

    cat = await rpc('agent.tools.list', {})
    assert len(cat['tools']) >= 3 and cat['tools'][0]['source'], cat
    p = await rpc('agent.tools.prompt', {'tools': ['pg_get_repo'], 'overrides': {'pg_get_repo': 'ПОДМЕНА'}, 'protocol': 'react'})
    assert 'ПОДМЕНА' in p['prompt'] and [b['kind'] for b in p['blocks']][-1] == 'tools', p['blocks']
    c = await rpc('agent.tools.call', {'tool': 'pg_list_issues', 'arguments': {'limit': 2, 'лишний': 1}, 'allowed': ['pg_list_issues']})
    assert c['accepted'] == {'limit': 2} and c['dropped'] == {'лишний': 1}, c
    assert c['observation'].startswith('Результат pg_list_issues: '), c['observation'][:60]
    out = await rpc('agent.tools.call', {'tool': 'pg_get_repo', 'arguments': {}, 'allowed': ['pg_list_issues']})
    assert out['ok'] is False and 'scope' in (out['error'] or ''), out
    await nc.close(); print('OK')

asyncio.run(main())
"
```

Ожидается: `OK`. (Проверка `agent.tools.step` по шине — в Task 6 через HTTP, чтобы не гонять модель дважды.)

- [ ] **Step 5: Коммит**

```bash
git add agent/main.py
git commit -m "Полигон тулов: четыре RPC агента — каталог, промпт, вызов, такт модели"
```

---

### Task 6: Бекенд-прокси

**Files:**
- Create: `backend/src/tools.ts`
- Modify: `backend/src/index.ts`

**Interfaces:**
- Consumes: сабжекты из Task 5, `NatsConnection` из `index.ts`.
- Produces: `registerToolRoutes(app: FastifyInstance, nc: NatsConnection): void` и четыре HTTP-ручки: `GET /api/tools`, `POST /api/tools/prompt`, `POST /api/tools/call`, `POST /api/tools/step`.

- [ ] **Step 1: Создать `backend/src/tools.ts`**

```ts
import type { FastifyInstance, FastifyReply } from "fastify";
import { StringCodec, type NatsConnection } from "nats";

// Ручки полигона /tools — тонкий прокси в агента. Реестр инструментов, их
// исполнение и вызовы модели живут там; бекенд только доставляет запрос по шине
// и возвращает ответ как есть, ничего не интерпретируя.

const sc = StringCodec();

// Таймауты разные по природе вызова: каталог и промпт — это чтение в памяти
// агента, вызов тула идёт в Postgres, а такт модели — поход в OpenRouter.
const TIMEOUT_FAST = 5000;
const TIMEOUT_CALL = 30000;
const TIMEOUT_STEP = 60000;

async function agentRpc(
  nc: NatsConnection,
  subject: string,
  payload: unknown,
  timeout: number,
): Promise<unknown> {
  const m = await nc.request(subject, sc.encode(JSON.stringify(payload ?? {})), {
    timeout,
  });
  return JSON.parse(sc.decode(m.data));
}

async function proxy(
  nc: NatsConnection,
  subject: string,
  payload: unknown,
  reply: FastifyReply,
  timeout: number,
): Promise<FastifyReply> {
  try {
    return reply.send(await agentRpc(nc, subject, payload, timeout));
  } catch (err) {
    return reply.code(504).send({ error: `agent unavailable: ${String(err)}` });
  }
}

export function registerToolRoutes(app: FastifyInstance, nc: NatsConnection): void {
  app.get("/api/tools", async (_req, reply) =>
    proxy(nc, "agent.tools.list", {}, reply, TIMEOUT_FAST),
  );

  app.post("/api/tools/prompt", async (req, reply) =>
    proxy(nc, "agent.tools.prompt", req.body ?? {}, reply, TIMEOUT_FAST),
  );

  app.post("/api/tools/call", async (req, reply) =>
    proxy(nc, "agent.tools.call", req.body ?? {}, reply, TIMEOUT_CALL),
  );

  app.post("/api/tools/step", async (req, reply) =>
    proxy(nc, "agent.tools.step", req.body ?? {}, reply, TIMEOUT_STEP),
  );
}
```

- [ ] **Step 2: Подключить в `backend/src/index.ts`**

К импортам добавить:

```ts
import { registerToolRoutes } from "./tools";
```

И после строки `app.log.info(\`connected to NATS at ${NATS_URL}\`);` добавить:

```ts
// Полигон инструментов (/tools) — четыре прокси-ручки в агента.
registerToolRoutes(app, nc!);
```

- [ ] **Step 3: Проверка**

```bash
sleep 3   # tsx watch перезапускает бекенд сам
curl -s localhost:8080/api/tools | python3 -c "
import json,sys
d=json.load(sys.stdin); t=d['tools']
assert len(t)>=3 and t[0]['source'] and t[0]['file'], t[0]
print('каталог: OK,', len(t), 'тулов')"

curl -s -X POST localhost:8080/api/tools/prompt -H 'Content-Type: application/json' \
  -d '{"tools":["pg_list_issues"],"protocol":"react"}' | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert 'pg_list_issues' in d['prompt'] and len(d['blocks'])>=2
print('промпт: OK')"

curl -s -X POST localhost:8080/api/tools/call -H 'Content-Type: application/json' \
  -d '{"tool":"pg_list_issues","arguments":{"limit":2,"foo":1},"allowed":["pg_list_issues"]}' | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert d['accepted']=={'limit':2} and d['dropped']=={'foo':1}, d
print('вызов: OK')"

curl -s -X POST localhost:8080/api/tools/step -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"ответь одним словом: тест"}],"tools":[],"temperature":0}' | python3 -c "
import json,sys
d=json.load(sys.stdin)
assert 'raw' in d and 'parse_ok' in d, d
print('такт модели: OK, tin =', d['tin'])"
```

Ожидается: четыре строки `OK`.

- [ ] **Step 4: Коммит**

```bash
git add backend/src/tools.ts backend/src/index.ts
git commit -m "Полигон тулов: HTTP-прокси четырёх RPC агента"
```

---

### Task 7: Страница `/tools` и реестр с исходниками

**Files:**
- Create: `frontend/src/tools.ts`
- Create: `frontend/src/models.ts`
- Create: `frontend/src/ToolCatalog.tsx`
- Create: `frontend/src/ToolsLab.tsx`
- Modify: `frontend/src/main.tsx`
- Modify: `frontend/src/App.tsx` (импорт `MODELS`, ссылка в шапке)
- Modify: `frontend/src/DbViewer.tsx`, `frontend/src/VectorLab.tsx`, `frontend/src/MemoryLab.tsx` (ссылки в шапке)
- Modify: `frontend/src/styles.css`

**Interfaces:**
- Consumes: `GET /api/tools` (Task 6).
- Produces: типы и помощники из `tools.ts` — `ToolInfo`, `ToolParam`, `PromptBlock`, `SystemPrompt`, `LedgerBlock`, `RunnerCheck`, `CallResult`, `StepResult`, `estTokens`, `castArg`, `fetchCatalog`, `fetchPrompt`, `callTool`, `modelStep`; компонент `ToolCatalog`; страница `ToolsLab` (default export).

- [ ] **Step 1: Создать `frontend/src/tools.ts`**

```ts
// Контракты страницы /tools и помощники к ней. Всё, что не рисует, — здесь,
// чтобы компоненты остались про разметку.

export interface ToolParam {
  name: string;
  type: string;
  default: string;
}

export interface ToolInfo {
  name: string;
  description: string;
  params: ToolParam[];
  signature: string;
  doc: string;
  file: string;
  line: number;
  source: string;
}

export interface PromptBlock {
  kind: "user_prompt" | "protocol" | "tools";
  text: string;
  tokens: number;
}

export interface SystemPrompt {
  prompt: string;
  blocks: PromptBlock[];
}

// Блок ленты контекста. kind нужен только для раскраски и подписи — в модель
// уходят одни role/text, как и в обычном диалоге.
export type BlockKind = "question" | "decision" | "observation";

export interface LedgerBlock {
  id: number;
  role: "user" | "assistant";
  kind: BlockKind;
  text: string;
  tool?: string;
}

export interface RunnerCheck {
  tool: string;
  known: boolean;
  allowed: boolean;
  accepted: Record<string, unknown>;
  dropped: Record<string, unknown>;
}

export interface CallResult {
  ok: boolean;
  data: unknown;
  error: string | null;
  accepted: Record<string, unknown>;
  dropped: Record<string, unknown>;
  observation: string;
}

export interface StepResult {
  raw: string;
  decision: Record<string, unknown> | null;
  parse_ok: boolean;
  kind: string;
  check: RunnerCheck | null;
  tin: number;
  tout: number;
}

// Та же грубая оценка, что в агенте (agent/agent.py::_est_tokens): ~4 символа
// на токен. Повторена один в один, чтобы числа на странице сходились с тем, что
// агент показывает в чате. Точные токены приходят вместе с тактом модели.
export function estTokens(text: string): number {
  return Math.max(1, Math.floor(text.length / 4));
}

// Пустое поле формы означает «не передавать параметр вовсе», а не «передать
// пустую строку»: у тула есть значения по умолчанию, и их видно в сигнатуре.
export function castArg(param: ToolParam, raw: string): unknown {
  if (raw.trim() === "") return undefined;
  if (param.type.startsWith("int") || param.type.startsWith("float")) {
    return Number(raw);
  }
  if (param.type.startsWith("bool")) return raw === "true";
  return raw;
}

async function rpc<T>(url: string, body: unknown): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = (await res.json()) as T & { error?: string };
  if (!res.ok) throw new Error(data.error ?? `Ошибка ${res.status}`);
  return data;
}

export async function fetchCatalog(): Promise<ToolInfo[]> {
  const res = await fetch("/api/tools");
  const data = (await res.json()) as { tools?: ToolInfo[]; error?: string };
  if (!res.ok || data.error) throw new Error(data.error ?? `Ошибка ${res.status}`);
  return data.tools ?? [];
}

export async function fetchPrompt(
  tools: string[],
  overrides: Record<string, string>,
  protocol: "react" | "plan",
): Promise<SystemPrompt> {
  const d = await rpc<SystemPrompt & { error?: string }>("/api/tools/prompt", {
    tools,
    overrides,
    protocol,
  });
  if (d.error) throw new Error(d.error);
  return d;
}

export async function callTool(
  tool: string,
  args: Record<string, unknown>,
  allowed: string[],
): Promise<CallResult> {
  const d = await rpc<CallResult & { error?: string | null }>("/api/tools/call", {
    tool,
    arguments: args,
    allowed,
  });
  // Внимание: d.error здесь — это НЕ сбой транспорта, а поле конверта
  // {ok, data, error} самого инструмента. Ошибка тула — часть его контракта, и
  // она должна доехать до ленты контекста, а не превратиться в исключение.
  // Признак того, что агент вообще не ответил, — отсутствие observation.
  if (d.observation === undefined) throw new Error(d.error ?? "агент не ответил");
  return d;
}

export async function modelStep(
  messages: { role: string; content: string }[],
  tools: string[],
  model: string,
  temperature: number | undefined,
  topP: number | undefined,
): Promise<StepResult> {
  const d = await rpc<StepResult & { error?: string }>("/api/tools/step", {
    messages,
    tools,
    model,
    temperature,
    top_p: topP,
  });
  if (d.raw === undefined) throw new Error(d.error ?? "агент не ответил");
  return d;
}
```

- [ ] **Step 2: Создать `frontend/src/models.ts` и починить `App.tsx`**

Перенести список моделей из `App.tsx` в новый файл (комментарий переезжает целиком — он объясняет выбор моделей и нужен ученикам):

```ts
// Модели для селектора (OpenRouter, цены за 1M токенов на 09.2026).
// Все — намеренно лёгкие и дешёвые: на уроке 4 придётся гонять сотни вызовов,
// и курс не должен упираться в бюджет. Роли у них разные:
//
//   deepseek-v4-flash-0731  $0.065/$0.18  дефолт. Версия зафиксирована датой:
//                           evals имеют смысл только на неизменной модели.
//   qwen3.7-flash           $0.030/$0.13  ещё дешевле и ДРУГОЙ вендор —
//                           берём её судьёй в уроке 4 (своей моделью судить нельзя).
//   gpt-oss-20b             $0.030/$0.13  открытые веса, все рычаги на месте.
//   mistral-nemo            $0.019/$0.03  самая дешёвая и самая слабая.
//                           Стоит в списке НАМЕРЕННО: на ней видно, как модель
//                           перестаёт держать JSON-протокол ReAct.
export const MODELS = [
  "deepseek/deepseek-v4-flash-0731",
  "qwen/qwen3.7-flash",
  "openai/gpt-oss-20b",
  "mistralai/mistral-nemo",
];
```

В `App.tsx` удалить этот блок и добавить импорт `import { MODELS } from "./models";`. Список моделей теперь один на весь фронт — иначе селектор на `/tools` разъедется с чатом при первой же правке.

- [ ] **Step 3: Создать `frontend/src/ToolCatalog.tsx`**

```tsx
import { estTokens, type ToolInfo } from "./tools";

// Реестр инструментов: контракт каждого тула и его исходник.
// Здесь же видно цену тула в токенах — сколько он добавляет в КАЖДЫЙ вызов
// модели, пока стоит галочка. Это и есть «tool-spam» со слайда урока 2, только
// в числах.

interface Props {
  tools: ToolInfo[];
  selected: string[];
  overrides: Record<string, string>;
  onToggle: (name: string) => void;
  onDescribe: (name: string, description: string) => void;
  onReset: (name: string) => void;
}

export function ToolCatalog({
  tools,
  selected,
  overrides,
  onToggle,
  onDescribe,
  onReset,
}: Props) {
  return (
    <div className="lab-panel">
      <div className="lab-step-title">
        Реестр инструментов · agent/tools/registry.py
      </div>
      {tools.length === 0 && (
        <div className="lab-hint">Реестр пуст — агент не отвечает?</div>
      )}
      {tools.map((t) => {
        const description = overrides[t.name] ?? t.description;
        const on = selected.includes(t.name);
        // Строка ровно в том виде, в каком тул попадёт в системный промпт.
        const line = `- ${t.signature} — ${description}`;
        return (
          <div key={t.name} className={`tl-tool${on ? " tl-tool-on" : ""}`}>
            <div className="tl-tool-head">
              <label className="tl-tool-pick">
                <input
                  type="checkbox"
                  checked={on}
                  onChange={() => onToggle(t.name)}
                />
                <code className="tool-sig">{t.signature}</code>
              </label>
              <span className="tl-cost">~{estTokens(line)} токенов в каждом вызове</span>
            </div>

            <label className="tl-field">
              description — по нему модель решает, КОГДА звать тул
              <textarea
                className="input tl-desc"
                rows={2}
                value={description}
                onChange={(e) => onDescribe(t.name, e.target.value)}
              />
            </label>
            {overrides[t.name] !== undefined && (
              <button type="button" className="ghost" onClick={() => onReset(t.name)}>
                ↺ вернуть описание из реестра
              </button>
            )}

            <div className="lab-hint">
              params:{" "}
              {t.params.length === 0
                ? "нет"
                : t.params
                    .map((p) => `${p.name}:${p.type}${p.default ? `=${p.default}` : ""}`)
                    .join(", ")}
              {" · "}returns: в реестре не описан — модель его не видит
            </div>
            {t.doc && <div className="lab-hint">докстринг: {t.doc}</div>}

            <details className="tl-source">
              <summary>
                ▸ код · {t.file}:{t.line}
              </summary>
              <pre className="ctx-msg-body">{t.source}</pre>
            </details>
          </div>
        );
      })}
    </div>
  );
}
```

- [ ] **Step 4: Создать `frontend/src/ToolsLab.tsx`**

```tsx
import { useEffect, useState } from "react";
import { ToolCatalog } from "./ToolCatalog";
import { fetchCatalog, type ToolInfo } from "./tools";

// Страница /tools — полигон инструментов.
//
// Цикл агента разобран на такты, и каждый такт запускается отдельной кнопкой:
// набор тулов → системный промпт → решение модели → проверка раннером →
// исполнение → наблюдение в контексте. Контекстом владеет ЭТА страница, а не
// агент: ровно как в уроке 1, где память — это список messages, который
// собираешь сам.

export default function ToolsLab() {
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [error, setError] = useState("");

  useEffect(() => {
    fetchCatalog()
      .then((list) => {
        setTools(list);
        // По умолчанию включены все — так страница сразу показывает рабочий
        // набор, а снятие галочек становится осознанным экспериментом.
        setSelected(list.map((t) => t.name));
      })
      .catch((e) => setError(String(e)));
  }, []);

  function toggle(name: string) {
    setSelected((prev) =>
      prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name],
    );
  }

  function describe(name: string, description: string) {
    setOverrides((prev) => ({ ...prev, [name]: description }));
  }

  function resetDescription(name: string) {
    setOverrides((prev) => {
      const next = { ...prev };
      delete next[name];
      return next;
    });
  }

  return (
    <div className="db-page">
      <header className="topbar">
        <h1 className="title">Инструменты · полигон вызова</h1>
        <div className="topbar-actions">
          <a className="ghost" href="/">
            ← К чату
          </a>
          <a className="ghost" href="/db">
            ⛁ БД
          </a>
          <a className="ghost" href="/vector">
            ≋ Векторы
          </a>
          <a className="ghost" href="/memory">
            ✦ Chroma
          </a>
        </div>
      </header>

      <div className="lab-body">
        {error && <div className="db-error">{error}</div>}

        <ToolCatalog
          tools={tools}
          selected={selected}
          overrides={overrides}
          onToggle={toggle}
          onDescribe={describe}
          onReset={resetDescription}
        />
      </div>
    </div>
  );
}
```

- [ ] **Step 5: Роут в `frontend/src/main.tsx`**

Добавить импорт `import ToolsLab from "./ToolsLab";` и ветку в цепочку выбора страницы — после `/memory`:

```tsx
const Page = path.startsWith("/db")
  ? DbViewer
  : path.startsWith("/vector")
    ? VectorLab
    : path.startsWith("/memory")
      ? MemoryLab
      : path.startsWith("/tools")
        ? ToolsLab
        : App;
```

- [ ] **Step 6: Ссылки в шапках остальных страниц**

В `App.tsx`, `DbViewer.tsx`, `VectorLab.tsx`, `MemoryLab.tsx` внутри `<div className="topbar-actions">` добавить ссылку (в `App.tsx` — перед ссылкой на `/db`, в остальных — последней):

```tsx
          <a className="ghost" href="/tools">
            🔧 Инструменты
          </a>
```

- [ ] **Step 7: Стили**

Дописать в конец `frontend/src/styles.css`:

```css
/* --- Полигон инструментов (/tools) -------------------------------------- */

.tl-tool {
  border: 1px solid #eee;
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
  background: #fff;
}
.tl-tool-on {
  border-color: #cfe3ff;
  background: #fbfdff;
}
.tl-tool-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.tl-tool-pick {
  display: flex;
  align-items: center;
  gap: 8px;
  cursor: pointer;
}
.tl-cost {
  font-size: 12px;
  color: #888;
  white-space: nowrap;
}
.tl-field {
  display: block;
  font-size: 12px;
  color: #888;
  margin-top: 8px;
}
.tl-desc {
  width: 100%;
  margin-top: 4px;
  font-size: 13px;
}
.tl-source > summary {
  cursor: pointer;
  font-size: 12px;
  color: #666;
  margin-top: 8px;
}

/* Лента контекста: цвет слева = функциональный блок, а не роль. */
.tl-blocks {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.tl-block {
  border-left: 3px solid #ddd;
  padding: 6px 10px;
  background: #fafafb;
  border-radius: 0 6px 6px 0;
}
.tl-block-head {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: #888;
}
.tl-block-new {
  box-shadow: 0 0 0 2px #ffe9a8;
}
.tl-k-user_prompt {
  border-left-color: #b6b6b6;
}
.tl-k-protocol {
  border-left-color: #8ab4f8;
}
.tl-k-tools {
  border-left-color: #7bc47f;
}
.tl-k-question {
  border-left-color: #f2a65a;
}
.tl-k-decision {
  border-left-color: #b58ce0;
}
.tl-k-observation {
  border-left-color: #7bc47f;
}
.tl-totals {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  font-size: 12px;
  color: #666;
  margin-bottom: 8px;
}
.tl-x {
  border: none;
  background: none;
  cursor: pointer;
  color: #b00;
  font-size: 12px;
}
.tl-args {
  display: flex;
  gap: 10px;
  flex-wrap: wrap;
  align-items: flex-end;
}
.tl-arg {
  display: flex;
  flex-direction: column;
  font-size: 12px;
  color: #888;
}
.tl-arg input {
  width: 130px;
}
.tl-runner {
  display: flex;
  gap: 14px;
  flex-wrap: wrap;
  font-size: 12px;
  margin-top: 6px;
}
.tl-chip-ok {
  color: #2b7a2b;
}
.tl-chip-bad {
  color: #b00;
}
.tl-raw {
  max-height: 220px;
  overflow: auto;
}
.tl-counters {
  display: flex;
  gap: 16px;
  font-size: 12px;
  color: #666;
}
```

- [ ] **Step 8: Проверка**

```bash
docker compose exec -T frontend npx tsc --noEmit -p tsconfig.json && echo "TS: OK"
curl -s localhost:5173/tools | grep -q '<div id="root">' && echo "страница отдаётся: OK"
```

Дальше открыть http://localhost:5173/tools и убедиться глазами:
- список тулов с галочками (все включены), сигнатуры вида `pg_list_issues(limit:int=10, offset:int=0)`;
- у каждого — цена в токенах, поле `description`, строка `params` и пометка про `returns`;
- `▸ код` раскрывается и показывает исходник с путём `tools/postgres.py:42`;
- правка `description` показывает кнопку «вернуть описание из реестра», и она работает;
- ссылка «🔧 Инструменты» есть в шапке всех четырёх остальных страниц.

- [ ] **Step 9: Коммит**

```bash
git add frontend/src/tools.ts frontend/src/models.ts frontend/src/ToolCatalog.tsx frontend/src/ToolsLab.tsx frontend/src/main.tsx frontend/src/App.tsx frontend/src/DbViewer.tsx frontend/src/VectorLab.tsx frontend/src/MemoryLab.tsx frontend/src/styles.css
git commit -m "Полигон тулов: страница /tools с реестром, контрактами и исходниками"
```

---

### Task 8: Живой системный промпт

**Files:**
- Modify: `frontend/src/ToolsLab.tsx`

**Interfaces:**
- Consumes: `fetchPrompt` (Task 7), `GET /api/tools/prompt` (Task 6).
- Produces: состояние `system: SystemPrompt | null` и `protocol: "react" | "plan"` в `ToolsLab` — их используют Task 9–11.

- [ ] **Step 1: Состояние и загрузка промпта**

В `ToolsLab.tsx` добавить к импортам `fetchPrompt` и типы `PromptBlock`, `SystemPrompt`, а к состоянию:

```tsx
  const [protocol, setProtocol] = useState<"react" | "plan">("react");
  const [system, setSystem] = useState<SystemPrompt | null>(null);
```

И эффект, который пересобирает промпт при любом изменении среза, подмен или протокола:

```tsx
  // Системный промпт живой: срез тулов, подмены описаний и протокол собираются
  // в него на стороне агента — той же функцией, что работает в чате. Задержка
  // нужна, чтобы правка description не била в бекенд на каждую букву.
  useEffect(() => {
    const id = setTimeout(() => {
      fetchPrompt(selected, overrides, protocol)
        .then(setSystem)
        .catch((e) => setError(String(e)));
    }, 250);
    return () => clearTimeout(id);
  }, [selected, overrides, protocol]);
```

- [ ] **Step 2: Панель промпта**

Добавить в тот же файл компонент (над `export default function ToolsLab`):

```tsx
const BLOCK_LABEL: Record<string, string> = {
  user_prompt: "системный промпт стенда (⚙ на главной)",
  protocol: "протокол режима",
  tools: "схемы инструментов",
  question: "запрос пользователя",
  decision: "решение модели",
  observation: "наблюдение — результат инструмента",
};

function SystemPanel({
  system,
  protocol,
  onProtocol,
}: {
  system: SystemPrompt | null;
  protocol: "react" | "plan";
  onProtocol: (p: "react" | "plan") => void;
}) {
  const total = system?.blocks.reduce((s, b) => s + b.tokens, 0) ?? 0;
  return (
    <div className="lab-panel">
      <div className="lab-step-title">
        Системный промпт — то, что реально уйдёт модели
      </div>
      <div className="lab-row">
        <label className="tl-arg">
          протокол
          <select value={protocol} onChange={(e) => onProtocol(e.target.value as "react" | "plan")}>
            <option value="react">ReAct</option>
            <option value="plan">Plan-Execute</option>
          </select>
        </label>
        <span className="tl-cost">~{total} токенов — и они уходят в КАЖДЫЙ вызов</span>
      </div>
      <div className="tl-blocks">
        {(system?.blocks ?? []).map((b: PromptBlock, i) => (
          <div key={i} className={`tl-block tl-k-${b.kind}`}>
            <div className="tl-block-head">
              <span>{BLOCK_LABEL[b.kind] ?? b.kind}</span>
              <span>~{b.tokens} токенов</span>
            </div>
            <pre className="ctx-msg-body">{b.text || "(пусто)"}</pre>
          </div>
        ))}
      </div>
      <div className="lab-hint">
        Разница между ReAct и Plan-Execute — это текст выше и форма цикла, а не
        разные модели и не разный код инструментов.
      </div>
    </div>
  );
}
```

И отрисовать её в разметке страницы сразу после `<ToolCatalog … />`:

```tsx
        <SystemPanel system={system} protocol={protocol} onProtocol={setProtocol} />
```

- [ ] **Step 3: Проверка**

```bash
docker compose exec -T frontend npx tsc --noEmit -p tsconfig.json && echo "TS: OK"
```

Глазами на http://localhost:5173/tools:
- три цветных блока промпта с токенами; общая сумма подписана «уходит в КАЖДЫЙ вызов»;
- снятие галочки с тула убирает его строку из блока «схемы инструментов» и уменьшает сумму;
- снятие всех галочек оставляет блок инструментов пустым;
- правка `description` через полсекунды меняет текст блока;
- переключение протокола на Plan-Execute меняет блок «протокол режима».

- [ ] **Step 4: Коммит**

```bash
git add frontend/src/ToolsLab.tsx
git commit -m "Полигон тулов: живой системный промпт с разбивкой на блоки и ценой"
```

---

### Task 9: Ручной вызов, панель раннера и лента контекста

**Files:**
- Create: `frontend/src/ContextLedger.tsx`
- Modify: `frontend/src/ToolsLab.tsx`

**Interfaces:**
- Consumes: `callTool`, `castArg`, `estTokens`, типы `CallResult`, `LedgerBlock` (Task 7); состояние `selected`, `system` (Task 8).
- Produces: компонент `ContextLedger`, компонент `RunnerPanel` (экспортируется из `ContextLedger.tsx`, используется и в Task 10), состояние `blocks: LedgerBlock[]` и функция `push(block)` в `ToolsLab`.

- [ ] **Step 1: Создать `frontend/src/ContextLedger.tsx`**

```tsx
import { estTokens, type LedgerBlock, type RunnerCheck, type SystemPrompt } from "./tools";

// Лента контекста — то, что уйдёт в модель на следующем такте.
//
// Главное, что она показывает: контекст это не «промпт», а список блоков,
// который растёт от каждого вызова инструмента. Системная часть и схемы тулов
// повторяются в КАЖДОМ вызове целиком, история только прибавляется — отсюда и
// берётся счёт за prefill.

const KIND_LABEL: Record<string, string> = {
  question: "запрос пользователя",
  decision: "решение модели",
  observation: "наблюдение — результат инструмента",
};

interface Props {
  system: SystemPrompt | null;
  blocks: LedgerBlock[];
  lastId: number | null;
  onRemove: (id: number) => void;
  onClear: () => void;
}

export function ContextLedger({ system, blocks, lastId, onRemove, onClear }: Props) {
  const systemTokens = system?.blocks.reduce((s, b) => s + b.tokens, 0) ?? 0;
  const restTokens = blocks.reduce((s, b) => s + estTokens(b.text), 0);
  return (
    <div className="lab-panel">
      <div className="lab-step-title">Контекст — что уйдёт в модель</div>
      <div className="tl-totals">
        <span>блоков: {blocks.length + 1}</span>
        <span>всего ~{systemTokens + restTokens} токенов</span>
        <span>из них system + схемы тулов: ~{systemTokens} в каждом вызове</span>
        <button type="button" className="ghost" onClick={onClear}>
          ✕ Очистить историю
        </button>
      </div>

      <div className="tl-blocks">
        <div className="tl-block tl-k-protocol">
          <div className="tl-block-head">
            <span>system — слой НАД лентой, не реплика в ней</span>
            <span>~{systemTokens} токенов</span>
          </div>
          <pre className="ctx-msg-body">{system?.prompt ?? "(промпт не загружен)"}</pre>
        </div>

        {blocks.map((b) => (
          <div
            key={b.id}
            className={`tl-block tl-k-${b.kind}${b.id === lastId ? " tl-block-new" : ""}`}
          >
            <div className="tl-block-head">
              <span>
                {b.role} · {KIND_LABEL[b.kind]}
                {b.tool ? ` · ${b.tool}` : ""}
              </span>
              <span>
                ~{estTokens(b.text)} токенов
                <button
                  type="button"
                  className="tl-x"
                  title="убрать блок из контекста"
                  onClick={() => onRemove(b.id)}
                >
                  ✕
                </button>
              </span>
            </div>
            <pre className="ctx-msg-body">{b.text}</pre>
          </div>
        ))}
      </div>

      <div className="lab-hint">
        Блоки можно удалять: контекст — это список, которым владеешь ты, а не
        история, которую кто-то ведёт за тебя. Модель между вызовами не помнит
        ничего.
      </div>
    </div>
  );
}

// Что раннер сделал с аргументами: то же правило (registry.split_args), по
// которому они фильтруются на самом деле. Модель просит вызов — исполняет код.
export function RunnerPanel({
  check,
  accepted,
  dropped,
}: {
  check?: RunnerCheck | null;
  accepted?: Record<string, unknown>;
  dropped?: Record<string, unknown>;
}) {
  const acc = check?.accepted ?? accepted ?? {};
  const drop = check?.dropped ?? dropped ?? {};
  return (
    <div className="tl-runner">
      {check && (
        <>
          <span className={check.known ? "tl-chip-ok" : "tl-chip-bad"}>
            {check.known ? "✓ тул есть в реестре" : "✕ такого тула нет"}
          </span>
          <span className={check.allowed ? "tl-chip-ok" : "tl-chip-bad"}>
            {check.allowed ? "✓ входит в срез" : "✕ вне среза этого агента"}
          </span>
        </>
      )}
      <span className="tl-chip-ok">принято: {JSON.stringify(acc)}</span>
      <span className={Object.keys(drop).length ? "tl-chip-bad" : ""}>
        отброшено: {JSON.stringify(drop)}
      </span>
    </div>
  );
}
```

- [ ] **Step 2: Лента и ручной вызов в `ToolsLab.tsx`**

Добавить импорты `ContextLedger`, `RunnerPanel`, `callTool`, `castArg`, типы `CallResult`, `LedgerBlock`, `BlockKind`, а также `useRef` из `react`. Добавить состояние:

```tsx
  const nextId = useRef(1);
  const [blocks, setBlocks] = useState<LedgerBlock[]>([]);
  const [lastId, setLastId] = useState<number | null>(null);
  const [question, setQuestion] = useState("сколько открытых issues в репозитории?");
  const [callName, setCallName] = useState("");
  const [callArgs, setCallArgs] = useState<Record<string, string>>({});
  const [extraName, setExtraName] = useState("");
  const [extraValue, setExtraValue] = useState("");
  const [callResult, setCallResult] = useState<CallResult | null>(null);
  const [busy, setBusy] = useState(false);
```

И функции работы с лентой:

```tsx
  // id блока — простой счётчик в ref: он нужен только для удаления и подсветки.
  // Именно ref, а не длина списка: блоки можно удалять, и id тогда начали бы
  // повторяться. И считать его внутри setBlocks нельзя — в StrictMode апдейтер
  // вызывается дважды.
  function push(role: "user" | "assistant", kind: BlockKind, text: string, tool?: string) {
    const id = nextId.current++;
    setBlocks((prev) => [...prev, { id, role, kind, text, tool }]);
    setLastId(id);
  }

  function removeBlock(id: number) {
    setBlocks((prev) => prev.filter((b) => b.id !== id));
  }

  async function runManualCall() {
    if (!callName || busy) return;
    setBusy(true);
    setError("");
    try {
      const tool = tools.find((t) => t.name === callName);
      const args: Record<string, unknown> = {};
      for (const p of tool?.params ?? []) {
        const value = castArg(p, callArgs[p.name] ?? "");
        if (value !== undefined) args[p.name] = value;
      }
      // Лишний аргумент вводится руками специально: на нём видно, что раннер
      // выбрасывает всё, чего нет в контракте тула (вопрос из домашки урока 2).
      if (extraName.trim()) args[extraName.trim()] = extraValue;

      const res = await callTool(callName, args, selected);
      setCallResult(res);
      push("user", "observation", res.observation, callName);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
```

- [ ] **Step 3: Разметка панели вызова и ленты**

Добавить в разметку после `<SystemPanel … />`:

```tsx
        <div className="lab-panel">
          <div className="lab-step-title">Ручной вызов — без модели</div>
          <div className="lab-row">
            <select
              value={callName}
              onChange={(e) => {
                setCallName(e.target.value);
                setCallArgs({});
                setCallResult(null);
              }}
            >
              <option value="">— выбери инструмент —</option>
              {tools
                .filter((t) => selected.includes(t.name))
                .map((t) => (
                  <option key={t.name} value={t.name}>
                    {t.name}
                  </option>
                ))}
            </select>
          </div>

          <div className="tl-args">
            {(tools.find((t) => t.name === callName)?.params ?? []).map((p) => (
              <label key={p.name} className="tl-arg">
                {p.name}:{p.type}
                <input
                  className="input"
                  placeholder={p.default || "—"}
                  value={callArgs[p.name] ?? ""}
                  onChange={(e) =>
                    setCallArgs((prev) => ({ ...prev, [p.name]: e.target.value }))
                  }
                />
              </label>
            ))}
            <label className="tl-arg">
              лишний аргумент (имя)
              <input
                className="input"
                placeholder="напр. foo"
                value={extraName}
                onChange={(e) => setExtraName(e.target.value)}
              />
            </label>
            <label className="tl-arg">
              его значение
              <input
                className="input"
                value={extraValue}
                onChange={(e) => setExtraValue(e.target.value)}
              />
            </label>
            <button
              type="button"
              className="save"
              onClick={runManualCall}
              disabled={!callName || busy}
            >
              {busy ? "Вызываю…" : "Вызвать"}
            </button>
          </div>

          {callResult && (
            <div className={`tool-card ${callResult.ok ? "tool-ok" : "tool-err"}`}>
              <div className="tool-card-head">
                <code>{callName}</code>
                <span>{callResult.ok ? "ok: true" : `ok: false — ${callResult.error}`}</span>
              </div>
              <RunnerPanel accepted={callResult.accepted} dropped={callResult.dropped} />
              <pre className="tool-card-body tl-raw">
                {JSON.stringify(callResult.data, null, 2)}
              </pre>
            </div>
          )}

          <div className="lab-hint">
            Результат сразу уходит в контекст — рост контекста и есть плата за
            вызов инструмента. Ошибка тула тоже уходит: {"{ok: false, error}"} —
            часть контракта, по ней модель может исправиться.
          </div>
        </div>

        <div className="lab-panel">
          <div className="lab-step-title">Запрос пользователя</div>
          <div className="lab-row">
            <input
              className="input mem-query"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
            />
            <button
              type="button"
              className="ghost"
              onClick={() => question.trim() && push("user", "question", question.trim())}
            >
              + Положить в контекст
            </button>
          </div>
        </div>

        <ContextLedger
          system={system}
          blocks={blocks}
          lastId={lastId}
          onRemove={removeBlock}
          onClear={() => {
            setBlocks([]);
            setLastId(null);
          }}
        />
```

- [ ] **Step 4: Проверка**

```bash
docker compose exec -T frontend npx tsc --noEmit -p tsconfig.json && echo "TS: OK"
```

Глазами на http://localhost:5173/tools:
- вызов `pg_list_issues` с `limit=2` возвращает `ok: true` и строки из БД;
- заполненный «лишний аргумент» показан в панели раннера как отброшенный, а `limit` — как принятый;
- наблюдение появилось в ленте, подсвечено, у него посчитаны токены, шапка ленты выросла;
- крестик убирает блок из ленты, «Очистить историю» убирает все, system остаётся;
- вызов тула, с которого снята галочка, не предлагается в селекторе; если снять галочку после выбора — вызов возвращает `ok: false` с `out of this agent's scope`.

- [ ] **Step 5: Коммит**

```bash
git add frontend/src/ContextLedger.tsx frontend/src/ToolsLab.tsx
git commit -m "Полигон тулов: ручной вызов, панель раннера и лента контекста"
```

---

### Task 10: Такт модели

**Files:**
- Modify: `frontend/src/ToolsLab.tsx`

**Interfaces:**
- Consumes: `modelStep`, `MODELS`, типы `StepResult` (Task 7); `push`, `blocks`, `system`, `selected` (Task 9).
- Produces: состояние `step: StepResult | null`, счётчики `stepCount` / `parseFails`, функция `executeDecision(tool, args, raw)` — её переиспользует Task 11.

- [ ] **Step 1: Состояние и рычаги**

Добавить импорты `modelStep`, `MODELS`, тип `StepResult` и состояние:

```tsx
  const [model, setModel] = useState(MODELS[0]);
  const [temperature, setTemperature] = useState("");
  const [topP, setTopP] = useState("");
  const [step, setStep] = useState<StepResult | null>(null);
  const [stepCount, setStepCount] = useState(0);
  const [parseFails, setParseFails] = useState(0);
```

- [ ] **Step 2: Такт модели и исполнение решения**

```tsx
  // Контекст для модели собирается ровно так же, как в run_react: system первым
  // сообщением, дальше лента как есть.
  function contextForModel() {
    return [
      { role: "system", content: system?.prompt ?? "" },
      ...blocks.map((b) => ({ role: b.role, content: b.text })),
    ];
  }

  async function doStep() {
    if (busy || !system) return;
    setBusy(true);
    setError("");
    try {
      const num = (v: string) => (v.trim() === "" ? undefined : Number(v));
      const res = await modelStep(
        contextForModel(),
        selected,
        model,
        num(temperature),
        num(topP),
      );
      setStep(res);
      setStepCount((n) => n + 1);
      // Сбой формата — это и «не распарсилось», и «распарсилось, но type чужой».
      // Ровно этот счётчик просит таблица из домашки урока 2.
      if (!res.parse_ok || (res.kind !== "tool_call" && res.kind !== "final")) {
        setParseFails((n) => n + 1);
      }
      // Финальный ответ — это конец цикла, его кладём в ленту сразу.
      if (res.kind === "final") {
        push("assistant", "decision", String(res.decision?.answer ?? res.raw));
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  // Исполнение решения модели — отдельным действием, и это не украшение:
  // модель только ПРОСИТ вызов, выполняет его код. В ленту уходит и решение,
  // и наблюдение — ровно та пара сообщений, которую добавляет run_react.
  async function executeDecision(
    tool: string,
    args: Record<string, unknown>,
    raw: string,
  ) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const res = await callTool(tool, args, selected);
      push("assistant", "decision", raw, tool);
      push("user", "observation", res.observation, tool);
      setStep(null);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
```

- [ ] **Step 3: Панель такта**

Добавить в разметку между панелью «Запрос пользователя» и `<ContextLedger … />`:

```tsx
        <div className="lab-panel">
          <div className="lab-step-title">Шаг модели — один вызов LLM над лентой</div>
          <div className="lab-row">
            <select value={model} onChange={(e) => setModel(e.target.value)}>
              {MODELS.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
            <label className="tl-arg">
              temperature
              <input
                className="input"
                placeholder="по умолчанию"
                value={temperature}
                onChange={(e) => setTemperature(e.target.value)}
              />
            </label>
            <label className="tl-arg">
              top_p
              <input
                className="input"
                placeholder="по умолчанию"
                value={topP}
                onChange={(e) => setTopP(e.target.value)}
              />
            </label>
            <button type="button" className="save" onClick={doStep} disabled={busy || !system}>
              {busy ? "Думает…" : "Шаг модели"}
            </button>
          </div>

          <div className="tl-counters">
            <span>тактов: {stepCount}</span>
            <span>сбоев формата: {parseFails}</span>
            {step && (
              <span>
                точные токены такта: in {step.tin} / out {step.tout}
              </span>
            )}
          </div>

          {step && (
            <div className="tool-card">
              <div className="tool-card-head">
                <span>сырой ответ модели</span>
                <span className={step.parse_ok ? "tl-chip-ok" : "tl-chip-bad"}>
                  {step.parse_ok ? `_parse_json: ok, type=${step.kind || "—"}` : "_parse_json: не разобрал"}
                </span>
              </div>
              <pre className="tool-card-body tl-raw">{step.raw || "(пусто)"}</pre>

              {step.kind === "tool_call" && step.check && (
                <>
                  <RunnerPanel check={step.check} />
                  <div className="lab-row">
                    <button
                      type="button"
                      className="save"
                      disabled={busy || !step.check.known || !step.check.allowed}
                      onClick={() =>
                        executeDecision(
                          step.check!.tool,
                          (step.decision?.arguments as Record<string, unknown>) ?? {},
                          step.raw,
                        )
                      }
                    >
                      ▶ Выполнить вызов
                    </button>
                    <span className="lab-hint">
                      Пока не нажал — не выполнено. Модель попросила, решает код.
                    </span>
                  </div>
                </>
              )}
            </div>
          )}

          <div className="lab-hint">
            Ограничителя шагов здесь нет намеренно: stop-condition — это твой
            цикл, и на полигоне им работаешь ты. Сколько тактов ты готов
            оплатить, столько и будет.
          </div>
        </div>
```

- [ ] **Step 4: Проверка**

```bash
docker compose exec -T frontend npx tsc --noEmit -p tsconfig.json && echo "TS: OK"
```

Глазами на http://localhost:5173/tools:
- положить вопрос «сколько открытых issues?» в контекст, нажать «Шаг модели»: виден сырой ответ, вердикт `_parse_json`, разобранный `tool_call`, панель раннера, точные `tin/tout`;
- «Выполнить вызов» дописывает в ленту два блока (решение и наблюдение), контекст растёт;
- второй «Шаг модели» даёт `final`, ответ уходит в ленту;
- переключение модели на `mistralai/mistral-nemo` и несколько тактов — счётчик «сбоев формата» растёт (это и есть замер из домашки урока 2);
- снять все галочки, очистить ленту, задать тот же вопрос и сделать такт: модель отвечает без инструментов — видна разница «модель ≠ агент».

- [ ] **Step 5: Коммит**

```bash
git add frontend/src/ToolsLab.tsx
git commit -m "Полигон тулов: такт модели, панель раннера и счётчик сбоев формата"
```

---

### Task 11: Plan-Execute тем же механизмом

**Files:**
- Modify: `frontend/src/ToolsLab.tsx`

**Interfaces:**
- Consumes: `step`, `executeDecision`, `protocol` (Task 8–10).
- Produces: отрисовка шагов плана с кнопкой «Выполнить» у каждого.

- [ ] **Step 1: Разбор плана и кнопки шагов**

В панель такта, после блока `step.kind === "tool_call"`, добавить:

```tsx
              {protocol === "plan" && Array.isArray(step.decision?.steps) && (
                <div className="tl-blocks">
                  <div className="lab-hint">
                    План составлен ОДНИМ вызовом и дальше не меняется. Шаги ниже
                    исполняет рантайм — модель в этом уже не участвует.
                  </div>
                  {(step.decision!.steps as Record<string, unknown>[]).map((s, i) => (
                    <div key={i} className="tl-block tl-k-decision">
                      <div className="tl-block-head">
                        <span>
                          шаг {i + 1}: {String(s.goal ?? "")}
                        </span>
                        <button
                          type="button"
                          className="ghost"
                          disabled={busy}
                          onClick={() =>
                            executeDecision(
                              String(s.tool ?? ""),
                              (s.arguments as Record<string, unknown>) ?? {},
                              JSON.stringify(s),
                            )
                          }
                        >
                          ▶ Выполнить
                        </button>
                      </div>
                      <pre className="ctx-msg-body">{JSON.stringify(s)}</pre>
                    </div>
                  ))}
                </div>
              )}
```

- [ ] **Step 2: Подпись у переключателя протокола**

В `SystemPanel` под селектором протокола добавить строку-подсказку:

```tsx
      <div className="lab-hint">
        В режиме Plan-Execute «Шаг модели» строит план целиком, а шаги плана ты
        выполняешь по одному теми же кнопками. Набор инструментов при этом тот
        же — меняется только текст протокола и форма цикла.
      </div>
```

- [ ] **Step 3: Проверка**

```bash
docker compose exec -T frontend npx tsc --noEmit -p tsconfig.json && echo "TS: OK"
```

Глазами: переключить протокол на Plan-Execute, очистить ленту, положить вопрос «дай сводку: репозиторий и свежие issues», нажать «Шаг модели» — приходит `{"steps": [...]}`, у каждого шага кнопка «Выполнить», нажатие дописывает решение и наблюдение в ленту.

- [ ] **Step 4: Коммит**

```bash
git add frontend/src/ToolsLab.tsx
git commit -m "Полигон тулов: Plan-Execute на том же механизме"
```

---

### Task 12: Карта уроков, README и приёмка

**Files:**
- Modify: `frontend/src/ToolsLab.tsx`
- Modify: `README.md`

**Interfaces:**
- Consumes: всё предыдущее.
- Produces: свёрнутый блок «что тут потрогать по урокам» и строка `/tools` в таблице страниц README.

- [ ] **Step 1: Карта уроков на странице**

Добавить в `ToolsLab.tsx` компонент и отрисовать его первым в `lab-body`:

```tsx
function LessonMap() {
  return (
    <details className="lab-panel">
      <summary className="lab-step-title">Что тут потрогать — по урокам</summary>
      <div className="lab-hint">
        <p>
          <b>Урок 1.</b> Контекст — это список, который собираешь ты: положи
          вопрос, выполни вызов, убери блок крестиком. Модель между тактами не
          помнит ничего. Переключатель протокола показывает, что ReAct и
          Plan-Execute — это текст в system плюс форма цикла.
        </p>
        <p>
          <b>Урок 2.</b> Галочки — срез реестра: видно цену каждого тула в
          токенах и то, что схемы уходят в КАЖДЫЙ вызов. Панель раннера отвечает
          на вопрос, что происходит с аргументами, которых у тула нет. Правка
          description меняет выбор модели без перезапуска агента. Счётчик сбоев
          формата — готовая таблица для замера по моделям.
        </p>
        <p>
          <b>Урок 3.</b> Твой memory_search появится здесь сам, как только
          окажется в реестре. Позови его заведомо мусорным запросом и посмотри,
          что retrieve всё равно вернёт top-k.
        </p>
      </div>
    </details>
  );
}
```

- [ ] **Step 2: README**

В таблицу страниц (после строки про `/memory`) добавить:

```markdown
| `/tools` | полигон инструментов: реестр, контракты, ручной вызов, такт модели, контекст по блокам |
```

В таблицу «Что где смотреть» после строки про `VectorLab.tsx` / `MemoryLab.tsx`:

```markdown
| `frontend/src/ToolsLab.tsx` | полигон инструментов: цикл агента, разобранный на такты |
| `backend/src/tools.ts` | четыре прокси-ручки полигона в агента |
```

- [ ] **Step 3: Приёмка по спеке**

Пройти все восемь пунктов раздела «Проверка» спеки и убедиться, что каждый выполняется. Отдельно — пункт 8, без ключа:

```bash
docker compose stop agent
OPENROUTER_API_KEY= docker compose up -d agent && sleep 5
docker compose ps agent | grep -q 'Up' && echo "агент жив без ключа: OK"
curl -s localhost:8080/api/tools | python3 -c "import json,sys; print('каталог без ключа: OK', len(json.load(sys.stdin)['tools']))"
curl -s -X POST localhost:8080/api/tools/call -H 'Content-Type: application/json' \
  -d '{"tool":"pg_get_repo","arguments":{},"allowed":["pg_get_repo"]}' | head -c 200
docker compose up -d agent   # вернуть с ключом из .env
```

Ожидается: контейнер `Up`, каталог отдаётся, ручной вызов работает; «Шаг модели» при этом возвращает понятную ошибку про отсутствующий ключ, а не молчаливый таймаут.

- [ ] **Step 4: Коммит**

```bash
git add frontend/src/ToolsLab.tsx README.md
git commit -m "Полигон тулов: карта уроков на странице и README"
```
