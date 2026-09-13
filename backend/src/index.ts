import { registerChatRoute } from "./chat";
import Fastify from "fastify";
import { connect, StringCodec, type NatsConnection } from "nats";
import {
  ALLOWED_TABLES,
  countRows,
  fetchRows,
  isAllowed,
  listColumns,
} from "./db";
import { syncAll } from "./github";
import {
  MAX_PKS,
  VECTOR_TABLES,
  buildDocument,
  buildId,
  buildMetadata,
  callVectorizer,
  collectionFor,
  fetchRowsByPk,
} from "./vector";
import { registerToolRoutes } from "./tools";

const NATS_URL = process.env.NATS_URL ?? "nats://nats:4222";
const PORT = Number(process.env.PORT ?? 8080);
const sc = StringCodec();

interface PromptBody {
  prompt?: string;
}

const app = Fastify({ logger: true });

// Подключаемся к NATS один раз на старте, с повторными попытками (агент/NATS могут стартовать чуть позже).
let nc: NatsConnection | null = null;
for (let attempt = 1; ; attempt++) {
  try {
    nc = await connect({ servers: NATS_URL });
    break;
  } catch (err) {
    app.log.warn(`NATS connect failed (attempt ${attempt}): ${String(err)}`);
    if (attempt >= 30) throw err;
    await new Promise((r) => setTimeout(r, 1000));
  }
}
app.log.info(`connected to NATS at ${NATS_URL}`);

// Полигон инструментов (/tools) — четыре прокси-ручки в агента.
registerToolRoutes(app, nc!);

// Системный промпт хранится в файле у Python-агента; backend лишь проксирует
// get/set туда через NATS request-reply.
const PROMPT_GET_SUBJECT = "agent.system_prompt.get";
const PROMPT_SET_SUBJECT = "agent.system_prompt.set";

app.get("/api/system-prompt", async (_req, reply) => {
  try {
    const m = await nc!.request(PROMPT_GET_SUBJECT, sc.encode("{}"), {
      timeout: 5000,
    });
    return reply.send(JSON.parse(sc.decode(m.data)));
  } catch (err) {
    return reply.code(504).send({ error: `agent unavailable: ${String(err)}` });
  }
});

app.post("/api/system-prompt", async (req, reply) => {
  const body = (req.body ?? {}) as PromptBody;
  if (typeof body.prompt !== "string") return reply.code(400).send({ error: "prompt должен быть строкой" });
  try {
    const m = await nc!.request(
      PROMPT_SET_SUBJECT,
      sc.encode(JSON.stringify({ prompt: body.prompt ?? "" })),
      { timeout: 5000 },
    );
    return reply.send(JSON.parse(sc.decode(m.data)));
  } catch (err) {
    return reply.code(504).send({ error: `agent unavailable: ${String(err)}` });
  }
});

// --- Просмотр БД: список таблиц и постраничное содержимое (read-only) ---

app.get("/api/db/tables", async () => {
  const tables = await Promise.all(
    Object.keys(ALLOWED_TABLES).map(async (name) => ({
      name,
      rowCount: await countRows(name),
      columns: await listColumns(name),
    })),
  );
  return { tables };
});

// Загрузить с GitHub все сущности для репозиториев, которые уже есть в БД (без ключа).
app.post("/api/db/sync", async (_req, reply) => {
  try {
    const synced = await syncAll();
    return { synced };
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return reply.code(502).send({ error: message });
  }
});

app.get("/api/db/tables/:name", async (req, reply) => {
  const { name } = req.params as { name: string };
  if (!isAllowed(name)) {
    return reply.code(404).send({ error: `table '${name}' is not allowed` });
  }

  const q = (req.query ?? {}) as { limit?: string; offset?: string };
  // limit ограничиваем диапазоном [1, 200], offset — неотрицательный. Оба передаются параметрами.
  const rawLimit = Number(q.limit ?? 25);
  const rawOffset = Number(q.offset ?? 0);
  if (!Number.isSafeInteger(rawLimit) || !Number.isSafeInteger(rawOffset)) {
    return reply.code(400).send({ error: "limit и offset должны быть целыми числами" });
  }
  const limit = Math.min(Math.max(rawLimit, 1), 200);
  const offset = Math.max(rawOffset, 0);

  const [columns, rowCount, rows] = await Promise.all([
    listColumns(name),
    countRows(name),
    fetchRows(name, limit, offset),
  ]);
  return { name, columns, rowCount, limit, offset, rows };
});

// --- Векторный полигон: Postgres → эмбеддер → Chroma (страницы /vector и /memory) ---

interface VectorizeBody {
  table?: string;
  pks?: unknown[][];
  columns?: string[];
}

interface RetrieveBody {
  collection?: string;
  query?: string;
  topK?: number;
}

// Готовность эмбеддера и Chroma (фронт опрашивает, пока модель грузится).
app.get("/api/vector/health", async (_req, reply) => {
  const { status, data } = await callVectorizer("/health");
  return reply.code(status).send(data);
});

// Таблицы, доступные для векторизации: первичный ключ + колонки-кандидаты в текст.
app.get("/api/vector/tables", async () => {
  const tables = await Promise.all(
    Object.entries(VECTOR_TABLES).map(async ([name, cfg]) => ({
      name,
      pk: cfg.pk,
      textColumns: cfg.textColumns,
      collection: collectionFor(name),
      rowCount: await countRows(name),
      columns: await listColumns(name),
    })),
  );
  return { tables };
});

// Главная кнопка страницы /vector: выбранные строки → документы → векторы → Chroma.
app.post("/api/vector/vectorize", async (req, reply) => {
  const body = (req.body ?? {}) as VectorizeBody;
  const table = body.table ?? "";
  const cfg = Object.prototype.hasOwnProperty.call(VECTOR_TABLES, table) ? VECTOR_TABLES[table] : undefined;
  if (!cfg) {
    return reply.code(404).send({ error: `table '${table}' is not allowed` });
  }
  if (!Array.isArray(body.pks) || body.pks.length === 0) {
    return reply.code(400).send({ error: "pks is required — выбери строки" });
  }
  if (body.pks.length > MAX_PKS) {
    return reply.code(400).send({ error: `не больше ${MAX_PKS} строк за раз` });
  }

  if (body.pks.some((pk) => !Array.isArray(pk) || pk.length !== cfg.pk.length ||
      pk.some((v) => typeof v !== "string" && typeof v !== "number"))) {
    return reply.code(400).send({ error: "pks: каждый ключ должен содержать значения всех колонок PK" });
  }
  if (body.columns !== undefined && (!Array.isArray(body.columns) || body.columns.some((c) => typeof c !== "string"))) {
    return reply.code(400).send({ error: "columns должен быть массивом имён колонок" });
  }
  // Колонки для текста: только реально существующие в таблице (information_schema).
  const known = new Set((await listColumns(table)).map((c) => c.name));
  const columns = (body.columns ?? cfg.textColumns).filter((c) => known.has(c));
  if (columns.length === 0) {
    return reply.code(400).send({ error: "columns пуст — выбери хотя бы одну колонку" });
  }

  const rows = await fetchRowsByPk(table, cfg.pk, body.pks);
  const items: { id: string; document: string; metadata: Record<string, unknown> }[] = [];
  const skipped: string[] = []; // строки без текста — вектору не из чего получиться
  for (const row of rows) {
    const id = buildId(table, cfg.pk, row);
    const document = buildDocument(row, columns);
    if (!document) {
      skipped.push(id);
      continue;
    }
    items.push({ id, document, metadata: buildMetadata(table, cfg.pk, row) });
  }
  if (items.length === 0) {
    return reply
      .code(400)
      .send({ error: "в выбранных строках и колонках нет текста", skipped });
  }

  const collection = collectionFor(table);
  const { status, data } = await callVectorizer("/vectorize", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ collection, items }),
  });
  if (status >= 400) return reply.code(status).send(data);

  // Склеиваем ответ для UI: документ + его вектор бок о бок.
  const vectors = (data.vectors ?? []) as number[][];
  return {
    collection,
    model: data.model,
    dim: data.dim,
    count: items.length,
    skipped,
    items: items.map((it, i) => ({ ...it, vector: vectors[i] ?? [] })),
  };
});

// Страница /memory: список коллекций, поиск по смыслу, очистка.
app.get("/api/memory/collections", async (_req, reply) => {
  const { status, data } = await callVectorizer("/collections");
  return reply.code(status).send(data);
});

app.post("/api/memory/retrieve", async (req, reply) => {
  const body = (req.body ?? {}) as RetrieveBody;
  if (typeof body.collection !== "string" || !body.collection || typeof body.query !== "string" || !body.query.trim()) {
    return reply.code(400).send({ error: "collection и query обязательны" });
  }
  const { status, data } = await callVectorizer("/retrieve", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      collection: body.collection,
      query: body.query,
      top_k: body.topK ?? 5,
    }),
  });
  return reply.code(status).send(data);
});

app.delete("/api/memory/collections/:name", async (req, reply) => {
  const { name } = req.params as { name: string };
  const { status, data } = await callVectorizer(
    `/collections/${encodeURIComponent(name)}`,
    { method: "DELETE" },
  );
  return reply.code(status).send(data);
});

registerChatRoute(app, nc!);

await app.listen({ port: PORT, host: "0.0.0.0" });
