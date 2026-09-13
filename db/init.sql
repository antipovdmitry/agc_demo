CREATE TABLE repos (
    id                    SERIAL PRIMARY KEY,
    owner                 TEXT NOT NULL,
    name                  TEXT NOT NULL,
    default_branch        TEXT,
    description           TEXT,
    stars                 INT,
    forks                 INT,
    open_issues           INT,
    pushed_at             TIMESTAMPTZ,
    last_fetched_at       TIMESTAMPTZ,
    commits_deepest_page  INT NOT NULL DEFAULT 0,
    pulls_deepest_page    INT NOT NULL DEFAULT 0,
    issues_deepest_page   INT NOT NULL DEFAULT 0,
    releases_deepest_page INT NOT NULL DEFAULT 0,
    UNIQUE (owner, name)
);

CREATE TABLE commits (
    sha           TEXT PRIMARY KEY,
    repo_id       INT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    message       TEXT,
    author_login  TEXT,
    author_name   TEXT,
    committed_at  TIMESTAMPTZ,
    url           TEXT
);
CREATE INDEX commits_repo_ts ON commits (repo_id, committed_at DESC);

CREATE TABLE pulls (
    repo_id       INT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    number        INT NOT NULL,
    title         TEXT,
    state         TEXT,
    author_login  TEXT,
    created_at    TIMESTAMPTZ,
    closed_at     TIMESTAMPTZ,
    merged_at     TIMESTAMPTZ,
    url           TEXT,
    PRIMARY KEY (repo_id, number)
);

CREATE TABLE issues (
    repo_id       INT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    number        INT NOT NULL,
    title         TEXT,
    state         TEXT,
    author_login  TEXT,
    created_at    TIMESTAMPTZ,
    closed_at     TIMESTAMPTZ,
    url           TEXT,
    PRIMARY KEY (repo_id, number)
);

CREATE TABLE releases (
    repo_id       INT NOT NULL REFERENCES repos(id) ON DELETE CASCADE,
    id            BIGINT NOT NULL,
    tag_name      TEXT,
    name          TEXT,
    published_at  TIMESTAMPTZ,
    url           TEXT,
    PRIMARY KEY (repo_id, id)
);

-- Состояние прогонов агента. Пустые до домашки урока 3 — наполняет их ученик.
--
-- Разделение ровно как на слайде: runs — денормализованная «шапка» для быстрой
-- выдачи, run_steps — ИСТОЧНИК ПРАВДЫ, один таймлайн с seq + ts. Если они
-- разошлись, прав таймлайн: шапку всегда можно пересобрать из него, наоборот —
-- нельзя. На слайде таймлайн назван run_messages; здесь run_steps, потому что
-- в него попадают не только сообщения, но и вызовы инструментов.
CREATE TABLE runs (
    id           UUID PRIMARY KEY,
    started_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at  TIMESTAMPTZ,
    -- planning | executing | done | failed | stopped — узлы стейт-машины.
    -- Три явных состояния лучше десяти флагов.
    status       TEXT NOT NULL,
    mode         TEXT,
    model        TEXT,
    question     TEXT,
    answer       TEXT,
    stop_reason  TEXT,
    tokens_in    INT NOT NULL DEFAULT 0,
    tokens_out   INT NOT NULL DEFAULT 0
);

CREATE TABLE run_steps (
    run_id       UUID NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    seq          INT  NOT NULL,
    ts           TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- decision | tool_call | observation | final | stop
    kind         TEXT NOT NULL,
    tool         TEXT,
    -- Ключ идемпотентности вызова: sha256(run_id + tool + канонизированные args).
    -- UNIQUE ниже превращает «не повторяться» из благого намерения в гарантию,
    -- которую даёт база, а не аккуратность кода.
    idem_key     TEXT,
    payload      JSONB,
    PRIMARY KEY (run_id, seq)
);
CREATE INDEX run_steps_ts_idx ON run_steps (run_id, ts);
CREATE UNIQUE INDEX run_steps_idem_idx ON run_steps (run_id, idem_key)
    WHERE idem_key IS NOT NULL;

-- Единственный репозиторий: https://github.com/openclaw/openclaw
INSERT INTO repos (owner, name, default_branch, description, stars, forks, open_issues, pushed_at)
VALUES (
    'openclaw',
    'openclaw',
    'main',
    'Your own personal AI assistant. Any OS. Any Platform. The lobster way. 🦞',
    377181, 78820, 7793,
    '2026-06-06T07:46:27Z'
);
