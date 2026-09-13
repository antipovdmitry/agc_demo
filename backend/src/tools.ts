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
// Весь такт модели ограничен asyncio.timeout(120), включая reasoning (см.
// agent/openrouter.py). Таймаут бекенда обязан быть больше — иначе на
// медленной модели бекенд отдаст «agent unavailable» раньше, чем агент вообще
// закончит свой (платный) запрос, хотя агент всё ещё жив и работает.
const TIMEOUT_STEP = 125000;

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
