Учебный стенд курса по инженерии AI-агентов.

Архитектура такая:
- `frontend/` — UI на React/TypeScript
- `backend/` — HTTP API на TypeScript/Fastify
- `nats` — шина сообщений между backend и агентом
- `postgres` — база с данными по репозиторию
- `chroma` — векторная БД (память для полигона `/vector` и `/memory`)
- `vectorizer/` — Python-сервис эмбеддингов + клиент Chroma

все выше - фактически обвязка для агентной логики:
- `agent/` — агентный runtime на Python (можно сделай любой свой)

Бэк на TS умеет скрейпить кусочек данных из GitHub-репозитория в Postgres, то есть наполнять БД. Дальше задача агента — научиться обращаться к этой БД через tools. То есть tool здесь - обычный read-only контракт поверх данных.

## Запуск

```bash
cp .env.example .env      # вписать свой ключ OpenRouter
docker compose up --build
```

UI — http://localhost:5173

| Страница | Что там |
|---|---|
| `/` | чат: режимы `llm` / `react` / `plan_execute`, справа — контекст, токены, tool calls |
| `/db` | смотрелка Postgres + кнопка «Выкачать с GitHub» |
| `/vector` | Postgres → эмбеддер → Chroma |
| `/memory` | retrieve из Chroma |
| `/tools` | полигон инструментов: реестр, контракты, ручной вызов, такт модели, контекст по блокам |

**Первым делом зайди на `/db` и нажми выкачку с GitHub** — без данных агенту не на что опираться. Скрейпинг идёт постранично, можно жать несколько раз, чтобы набрать больше коммитов и issues.

## Что где смотреть

| Файл | Что в нём |
|---|---|
| `agent/agent.py` | режимы `llm`, `react`, `plan_execute` — сам цикл |
| `agent/openrouter.py` | HTTP-клиент модели (стрим + usage) |
| `agent/stop_controller.py` | точки, где агента останавливают снаружи (домашка урока 4) |
| `agent/tools/base.py` | `ToolResult` — единый конверт `{ok, data, error}` |
| `agent/tools/registry.py` | реестр тулов: имя → описание → функция |
| `agent/tools/postgres.py` | сами read-only тулы поверх Postgres |
| `backend/src/github.ts` | скрейпинг GitHub в Postgres |
| `backend/src/db.ts` | read-only просмотр таблиц |
| `backend/src/vector.ts` | Postgres → документы → vectorizer |
| `vectorizer/main.py` | эмбеддинги + Chroma |
| `frontend/src/App.tsx` | визуализация запуска агента, токенов, контекста и tool calls |
| `frontend/src/VectorLab.tsx` / `MemoryLab.tsx` | векторный полигон и retrieve из памяти |
| `frontend/src/ToolsLab.tsx` | полигон инструментов: цикл агента, разобранный на такты |
| `backend/src/tools.ts` | четыре прокси-ручки полигона в агента |
| `VECTORIZATION.md` | весь процесс векторизации с примерами кода |

## Настройки, которые чаще всего меняют

| Что | Где | По умолчанию |
|---|---|---|
| Модель LLM | `.env` → `DEFAULT_MODEL`, селектор в UI | `deepseek/deepseek-v4-flash-0731` |
| Reasoning | ⚙ в UI, `.env` → `DEFAULT_REASONING_EFFORT` | `low`; `default` возвращает настройку провайдера |
| Температура / top_p | ⚙ в UI | по умолчанию модели |
| Системный промпт | ⚙ в UI (лежит в `agent/system_prompt.txt`) | — |
| Эмбеддер | `docker-compose.yml` → `EMBED_MODEL` | `intfloat/multilingual-e5-small` (384 dim) |
| Префиксы эмбеддера | `docker-compose.yml` → `EMBED_DOC_PREFIX` / `EMBED_QUERY_PREFIX` | `passage:` / `query:` |
| Лимит шагов агента | `agent/agent.py` → `MAX_REACT_STEPS` / `MAX_PLAN_STEPS` | 3 решения ReAct + максимум 1 финальный вызов; максимум 3 инструмента в плане |

Меняешь `EMBED_MODEL` — меняй и префиксы (у каждой модели свои) и удаляй старые коллекции на `/memory`: векторы разных моделей несовместимы.

## После правок кода

Исходники прокинуты в контейнеры (bind mount), пересборка нужна только когда меняются зависимости.

| Что правил | Что сделать |
|---|---|
| `agent/` | `docker compose restart agent` |
| `vectorizer/` | `docker compose restart vectorizer` |
| `frontend/src/` | ничего, у Vite горячая перезагрузка |
| `backend/src/` | обычно ничего (`tsx watch` сам подхватит), иначе `docker compose restart backend` |
| `requirements.txt` | `docker compose up -d --build agent vectorizer` |
| `package.json` | `docker compose up -d --build --renew-anon-volumes frontend backend` |
| `.env` / `docker-compose.yml` | `docker compose up -d` (обычный `restart` не перечитывает environment) |

Автоперезапуск по изменению файла зависит от того, долетают ли события файловой системы с хоста в контейнер — на macOS и Windows не всегда. Если правка не подхватилась, `restart` сервиса решает вопрос всегда.

`node_modules` живёт в анонимном томе контейнера; `--renew-anon-volumes` обновляет его после сборки. Именованные тома Postgres, Chroma и кеша моделей сохраняются. `docker compose down -v` удаляет данные: для обычного обновления зависимостей он не нужен.

## Если что-то не поднялось

| Симптом | Что делать |
|---|---|
| Чат долго ждёт | смотри статус, время и блок reasoning; один вызов модели ограничен 120 секундами, есть кнопка «Остановить» |
| `gpt-oss-20b` возвращает пустой ответ в ReAct | нестабильный текстовый JSON-протокол у этой модели; выбери DeepSeek или Qwen, подробности в отчёте аудита |
| «Шаг модели» ругается на ключ | нет `OPENROUTER_API_KEY` в `.env`; агент при этом жив — `/tools` в ручном режиме, `/db`, `/vector` и `/memory` работают |
| `/vector` и `/memory` серые | эмбеддер ещё грузится, статус видно наверху страницы; первый раз качается ~470 МБ |
| в `/db` пусто | не нажата выкачка с GitHub |
| GitHub отвечает 403 | лимит анонимных запросов, подожди или добавь `GITHUB_TOKEN` в `.env`, затем `docker compose up -d backend` |
| поменял эмбеддер, поиск сломался | другая модель = другое пространство: удали коллекции на `/memory` и поменяй префиксы |

Логи конкретного сервиса: `docker compose logs -f agent`.

Код специально написан под визуальное демо, поэтому там много комментариев, статусов и вывода в UI, это ок, сейчас главное понять суть как это все устроено внутри.

## Что уже работает, а что делает ученик

Стенд — стартовая версия курса. В ней три SQL-инструмента, обычный чат,
ReAct, Plan-Execute и отдельные полигоны инструментов/векторов/поиска.

- JSON в ReAct — текстовая договорённость с моделью, без `response_format` и
  native tool calling. Ошибка формата возможна; structured outputs — домашка 2.
- `/memory` ищет в Chroma. Агент сам туда пока не ходит: `memory_search` — домашка 3.
- `RunLog` не пишет в БД. Пустые `runs` / `run_steps` ожидаемы до домашки 3 (★).
- `StopController` пропускает всё; точки вызова работают, включая финал ReAct.
  Бюджеты/повторы/evals реализует ученик в домашке 4. Транспортные таймауты
  защищают от зависания, но не заменяют этот контроллер.
- Supervisor, воркеры, маршрутизация и слияние результатов — домашка 5.
- Эмбеддер — `intfloat/multilingual-e5-small`, 384 измерения, префиксы
  `passage:` / `query:`. FRIDA и reranker в стартовой версии не используются.

Системный промпт из ⚙ общий для режимов. Рантайм дописывает правила текущего
режима; в LLM явно сообщает об отсутствии инструментов. Настройка `DEFAULT_MODEL`
подтягивается из агента в селекторы. Снимки показывают фактические messages и
content, отдельно — возвращённый провайдером reasoning. Токены до получения
usage помечены как оценка; completion usage может включать reasoning.

GitHub-выкачка углубляется в историю, до трёх следующих страниц за нажатие.
Это локальная выборка, а не полный и постоянно обновляемый GitHub. Поле
`repos.open_issues` взято из GitHub `open_issues_count` (issues вместе с PR),
поэтому оно не равно числу строк `issues`. Подсчёт только issues — отдельный
SQL-инструмент из домашки 2.

## Проверки

```bash
docker compose exec -T agent python -m unittest discover -s tests -p 'test_*.py' -v
docker compose exec -T backend npx tsx --test tests/chat.test.ts
docker compose exec -T vectorizer python -m unittest discover -s tests -v
docker compose exec -T frontend npx tsc --noEmit
docker compose exec -T backend npx tsc --noEmit
docker compose exec -T frontend npm run build
# Живые данные: векторизует две существующие строки issues.
docker compose exec -T agent python tests/live_services.py
# Платные вызовы OpenRouter: четыре модели × три режима.
docker compose exec -T agent python tests/live_audit.py
```

[Результаты аудита и ограничения](docs/audits/2026-09-09-demo-audit.md).
