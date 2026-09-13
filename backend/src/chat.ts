import type { FastifyInstance } from "fastify";
import { StringCodec, type NatsConnection } from "nats";

const sc = StringCodec();
interface ChatBody {
  messages: { role: "user" | "assistant"; content: string }[];
  temperature?: number;
  top_p?: number;
  model?: string;
  mode?: "llm" | "react" | "plan_execute";
  reasoning_effort?: string;
}

// Отдельно ждём принятие запроса и ограничиваем весь прогон. Heartbeat — только
// транспортный keepalive, он не продлевает ни один срок ожидания агента.
export function registerChatRoute(
  app: FastifyInstance, nc: NatsConnection,
  timeouts = { ack: 5000, idle: 130000, total: 500000, heartbeat: 15000 },
): void {
  app.post<{ Body: ChatBody }>("/api/chat", { schema: { body: {
    type: "object", required: ["messages"], additionalProperties: false,
    properties: {
      messages: { type: "array", minItems: 1, items: {
        type: "object", required: ["role", "content"], additionalProperties: false,
        properties: { role: { type: "string", enum: ["user", "assistant"] }, content: { type: "string" } },
      } },
      model: { type: "string", minLength: 1 },
      mode: { type: "string", enum: ["llm", "react", "plan_execute"] },
      reasoning_effort: { type: "string", enum: ["default", "low", "medium", "high", "max"] },
      temperature: { type: "number", minimum: 0, maximum: 2 },
      top_p: { type: "number", minimum: 0, maximum: 1 },
    },
  } } }, async (req, reply) => {
    const reqId = crypto.randomUUID();
    const respSubject = `agent.resp.${reqId}`;
    const sub = nc.subscribe(respSubject);
    reply.hijack();
    const res = reply.raw;
    res.writeHead(200, {
      "Content-Type": "text/event-stream", "Cache-Control": "no-cache",
      Connection: "keep-alive", "X-Accel-Buffering": "no",
    });
    res.flushHeaders();
    let terminal = false;
    const cancel = () => nc.publish("agent.cancel", sc.encode(JSON.stringify({ reqId })));
    const fail = (error: string) => {
      if (terminal || res.destroyed) return;
      terminal = true;
      res.write(`data: ${JSON.stringify({ type: "error", error })}\n\n`);
      cancel();
      sub.unsubscribe();
    };
    const ack = setTimeout(() => fail("Агент не принял запрос за 5 секунд. Проверь контейнер agent."), timeouts.ack);
    let idle: ReturnType<typeof setTimeout> | undefined;
    const total = setTimeout(() => fail("Превышено время всего прогона агента."), timeouts.total);
    const heartbeat = setInterval(() => {
      if (!res.destroyed && !terminal) res.write(": keepalive\n\n");
    }, timeouts.heartbeat);
    res.on("close", () => {
      if (!terminal) cancel();
      sub.unsubscribe();
    });
    try {
      nc.publish("agent.requests", sc.encode(JSON.stringify({ ...req.body, reqId, reply: respSubject })));
      for await (const m of sub) {
        if (terminal || res.destroyed) break;
        const data = sc.decode(m.data);
        const parsed = JSON.parse(data) as { type?: string };
        clearTimeout(ack);
        if (idle) clearTimeout(idle);
        idle = setTimeout(() => fail("Агент перестал отвечать. Запрос остановлен."), timeouts.idle);
        res.write(`data: ${data}\n\n`);
        if (parsed.type === "done" || parsed.type === "error") {
          terminal = true;
          break;
        }
      }
    } catch (err) {
      app.log.error(err);
      fail(`Ошибка доставки ответа агента: ${String(err)}`);
    } finally {
      clearTimeout(ack);
      if (idle) clearTimeout(idle);
      clearTimeout(total);
      clearInterval(heartbeat);
      sub.unsubscribe();
      res.end();
    }
  });
}
