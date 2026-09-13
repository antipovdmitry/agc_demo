"""
Журнал прогона: место, где состояние агента переживает перезапуск.

Урок 3, вторая половина: LLM — компонент stateless и frozen, поэтому «агент
помнит» ровно настолько, насколько мы сами это записали. Пока прогон живёт
только в памяти процесса, падение контейнера стирает его целиком, а
«не повторяться» держится на аккуратности кода, а не на гарантии.

Принцип со слайда: Postgres — source of truth, не in-memory и не redis.
  • каждое значимое изменение — в runs;
  • каждый переход — отдельной строкой в run_steps (seq + ts, append-only).

Рантайм (agent.py) уже зовёт три метода в нужных местах и уже генерирует
run_id на каждый прогон. По умолчанию все они ничего не делают — агент
работает ровно как раньше, просто ничего не помнит.

ДОМАШКА УРОКА 3 — здесь. Таблицы runs и run_steps уже созданы в db/init.sql:
  1) писать шапку и шаги в Postgres (asyncpg уже в зависимостях, пул можно
     взять тот же, что в tools/postgres.py);
  2) идемпотентность: idem_key = sha256(run_id + tool + канонизированные args),
     на нём в БД висит UNIQUE — повтор вызова должен упираться в базу,
     а не в надежду;
  3) восстановление: по run_id перечитать таймлайн и понять, на чём остановились.

Смотреть результат удобно на /db — таблицы runs и run_steps там уже видны.
"""

from typing import Any


class RunLog:
    """Журнал-заглушка: ничего не пишет, ничего не помнит.

    Экземпляр создаётся на каждый прогон. Все методы async, потому что
    настоящая реализация ходит в Postgres.
    """

    async def start(self, run_id: str, *, mode: str, model: str, question: str) -> None:
        """Начало прогона — сюда просится INSERT в runs со статусом 'executing'."""

    async def step(
        self,
        run_id: str,
        seq: int,
        kind: str,
        *,
        tool: str | None = None,
        payload: Any = None,
    ) -> None:
        """Один переход. kind: decision | tool_call | observation | final | stop.

        Append-only: строки только добавляются, задним числом не правятся —
        иначе таймлайн перестаёт быть источником правды."""

    async def finish(
        self,
        run_id: str,
        *,
        status: str,
        answer: str | None = None,
        stop_reason: str | None = None,
        tokens_in: int = 0,
        tokens_out: int = 0,
    ) -> None:
        """Конец прогона: done | failed | stopped + итоговая сводка в шапку."""
