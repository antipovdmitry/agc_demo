import assert from "node:assert/strict";
import { test } from "node:test";
import Fastify from "fastify";
import type { NatsConnection } from "nats";
import { registerChatRoute } from "../src/chat";

class Subscription {
  queue: unknown[] = [];
  wake?: () => void;
  closed = false;
  push(obj: unknown) { this.queue.push({ data: Buffer.from(JSON.stringify(obj)) }); this.wake?.(); }
  unsubscribe() { this.closed = true; this.wake?.(); }
  async *[Symbol.asyncIterator]() {
    while (!this.closed) {
      if (!this.queue.length) await new Promise<void>((r) => { this.wake = r; });
      while (this.queue.length && !this.closed) yield this.queue.shift();
    }
  }
}
function setup(onRequest?: (sub: Subscription, body: any) => void) {
  const app = Fastify();
  const sub = new Subscription();
  const published: { subject: string; body: any }[] = [];
  const nc = {
    subscribe: () => sub,
    publish: (subject: string, data: Uint8Array) => {
      const body = JSON.parse(Buffer.from(data).toString());
      published.push({ subject, body });
      if (subject === "agent.requests") onRequest?.(sub, body);
    },
  } as unknown as NatsConnection;
  registerChatRoute(app, nc, { ack: 25, idle: 50, total: 120, heartbeat: 10 });
  return { app, sub, published };
}
const payload = { messages: [{ role: "user", content: "hello" }] };

test("absent agent yields terminal error and cancellation", async () => {
  const { app, sub, published } = setup();
  try {
    const response = await app.inject({ method: "POST", url: "/api/chat", payload });
    assert.equal(response.statusCode, 200);
    assert.match(response.body, /не принял запрос/);
    assert.match(response.body, /"type":"error"/);
    assert.ok(sub.closed);
    assert.equal(published.at(-1)?.subject, "agent.cancel");
    assert.equal(published[0].body.reqId, published.at(-1)?.body.reqId);
  } finally { await app.close(); }
});

test("successful stream forwards events and needs no cancellation", async () => {
  const { app, published } = setup((sub) => {
    sub.push({ type: "status", content: "accepted" });
    sub.push({ type: "token", content: "hello" });
    sub.push({ type: "done" });
  });
  try {
    const response = await app.inject({ method: "POST", url: "/api/chat", payload: { ...payload, reasoning_effort: "low" } });
    assert.match(response.body, /"type":"done"/);
    assert.match(response.body, /"content":"hello"/);
    assert.equal(published.length, 1);
    assert.equal(published[0].body.reasoning_effort,"low");
  } finally { await app.close(); }
});

test("agent disappearing after acknowledgement has bounded wait", async () => {
  const { app, published } = setup((sub) => sub.push({ type: "status", content: "accepted" }));
  try {
    const response = await app.inject({ method: "POST", url: "/api/chat", payload });
    assert.match(response.body, /перестал отвечать/);
    assert.equal(published.at(-1)?.subject, "agent.cancel");
  } finally { await app.close(); }
});

test("invalid messages, modes and inference params fail before NATS", async () => {
  const { app, published } = setup();
  try {
    for (const body of [ {messages:[]}, {messages:[{role:"system",content:"x"}]},
      {...payload,mode:"typo"}, {...payload,temperature:3}, {...payload,top_p:-1} ]) {
      const response=await app.inject({ method:"POST",url:"/api/chat",payload:body });
      assert.equal(response.statusCode,400);
    }
    assert.equal(published.length,0);
  } finally { await app.close(); }
});
