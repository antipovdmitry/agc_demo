"""
Реестр инструментов.

Единая точка, через которую рантайм (ReAct / Plan-Execute) узнаёт, какие
инструменты есть, как их описать модели в промпте и как безопасно выполнить
вызов по имени. Сама модель никогда не вызывает функции напрямую — только просит
вызов по имени, а execute() валидирует имя, фильтрует аргументы и обрабатывает ошибки.
"""

import inspect
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from .base import ToolResult, err
from .postgres import pg_get_repo, pg_list_commits, pg_list_issues

# Каталог agent/ — чтобы отдавать путь к файлу тула относительно него,
# а не абсолютный путь внутри контейнера.
_AGENT_DIR = Path(__file__).resolve().parent.parent


@dataclass
class Tool:
    name: str
    description: str
    # имя параметра → как он выглядит в подсказке модели (например, "limit:int=10")
    params: dict[str, str] = field(default_factory=dict)
    fn: Callable[..., Awaitable[ToolResult]] = None  # type: ignore[assignment]


TOOLS: dict[str, Tool] = {
    "pg_list_issues": Tool(
        name="pg_list_issues",
        description="локальная загруженная выборка issues, свежие сверху; не общее число issues на GitHub",
        params={"limit": "limit:int=10", "offset": "offset:int=0"},
        fn=pg_list_issues,
    ),
    "pg_list_commits": Tool(
        name="pg_list_commits",
        description="локальная загруженная выборка коммитов, свежие сверху",
        params={"limit": "limit:int=10", "offset": "offset:int=0"},
        fn=pg_list_commits,
    ),
    "pg_get_repo": Tool(
        name="pg_get_repo",
        description="информация о репозитории (owner, name, описание, статистика, время выкачки); open_issues — счётчик GitHub, включает открытые PR",
        params={},
        fn=pg_get_repo,
    ),
}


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


async def execute(
    name: str, arguments: dict | None, allowed: list[str] | None = None
) -> ToolResult:
    """Безопасно выполняет инструмент по имени.

    Валидирует имя, отбрасывает неизвестные аргументы и превращает любое
    исключение в ToolResult с ok=False — рантайм просто помещает это в наблюдение.

    allowed — необязательный белый список: даже если модель попросит вызов,
    которого нет в её срезе, он не выполнится. Показать инструменты в промпте
    и разрешить их вызывать — две РАЗНЫЕ вещи, и вторая проверяется кодом.
    """
    if allowed is not None and name not in allowed:
        return err(f"tool '{name}' is out of this agent's scope")

    tool = TOOLS.get(name)
    if tool is None:
        return err(f"unknown tool '{name}'")

    args = {} if arguments is None else arguments
    if not isinstance(args, dict):
        return err("arguments must be an object")

    # Правило фильтрации ровно одно и живёт в split_args — тем же правилом
    # полигон /tools показывает, что раннер принял, а что выбросил.
    safe_args, _ = split_args(name, args)
    try:
        return await tool.fn(**safe_args)
    except (ValueError, TypeError) as e:
        return err(f"invalid arguments: {e}")
    except Exception as e:  # noqa: BLE001 — ошибку БД тоже возвращаем в конверте
        return err(f"{type(e).__name__}: {e}")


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


def split_args(
    name: str, arguments: dict | None, allowed: list[str] | None = None
) -> tuple[dict, dict]:
    """Делит аргументы на принятые и отброшенные — ровно то, что делает execute().

    Отдельной функцией, чтобы полигон показывал не догадку фронта, а то самое
    правило, по которому аргументы фильтруются на самом деле. В execute() имя
    и срез (allowed) проверяются РАНЬШЕ аргументов: для неизвестного тула или
    тула вне среза до фильтрации аргументов дело просто не доходит. Здесь это
    единственное место, где живёт это правило, — вызывающий код (on_tools_call,
    run_single_step) передаёт тот же allowed и получает тот же вердикт: accepted
    пустой, dropped — все переданные аргументы, ничего не «принято мимо execute()».
    """
    args = arguments if isinstance(arguments, dict) else {}
    tool = TOOLS.get(name)
    out_of_scope = allowed is not None and name not in allowed
    if tool is None or out_of_scope:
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
