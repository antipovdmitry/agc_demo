"""Платная проверка живого стенда: docker compose exec -T agent python tests/live_audit.py.

Не входит в unittest discovery. Использует модели селектора, API, NATS и Postgres.
Отчёт сохраняется в /app/tests/live-results.json; ключи в него не попадают.
"""
import asyncio
import json
import os
import time
from pathlib import Path

import httpx

BASE = os.getenv("AUDIT_BASE_URL", "http://backend:8080")
MODELS = ["deepseek/deepseek-v4-flash-0731", "qwen/qwen3.7-flash", "openai/gpt-oss-20b", "mistralai/mistral-nemo"]

async def chat(client, model, mode):
    start = time.monotonic()
    first = None
    first_text = None
    events = []
    question = "Сколько звёзд у репозитория? Возьми число из БД и ответь кратко." if mode != "llm" else "Привет. Скажи одним предложением, есть ли у тебя сейчас инструменты."
    async with client.stream("POST", BASE + "/api/chat", json={"model": model, "mode": mode,
                            "messages": [{"role": "user", "content": question}]}) as response:
        async for line in response.aiter_lines():
            if line.startswith("data:"):
                ev = json.loads(line[5:])
                if first is None: first = round(time.monotonic() - start, 3)
                if ev["type"] == "token" and first_text is None: first_text = round(time.monotonic() - start, 3)
                events.append(ev)
    snapshots = [e for e in events if e["type"] == "snapshot"]
    tokens = "".join(e.get("content", "") for e in events if e["type"] == "token")
    result = {"model": model, "mode": mode, "seconds": round(time.monotonic()-start,2),
              "first_event_seconds": first, "first_text_seconds": first_text, "answer": tokens, "errors": [e for e in events if e["type"] == "error"],
              "terminal": events[-1]["type"] if events else None,
              "calls": len(snapshots), "tools": [e["name"] for e in events if e["type"] == "tool"],
              "usage": [{k:s[k] for k in ("tin","tout","estimated")} for s in snapshots],
              "reasoning_chars": [len(s.get("reasoning", "")) for s in snapshots]}
    # Проверяем фактическую форму цепочки и контекст каждого вызова.
    result["outputs_nonempty"] = all(s["output"] for s in snapshots)
    result["observations_in_context"] = all(
        any("Результат " in m["content"] for s in snapshots[1:] for m in s["messages"])
        for _ in result["tools"]
    ) if mode == "react" else None
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result

async def main():
    async with httpx.AsyncClient(timeout=510) as client:
        results = []
        for mode in ("llm", "react", "plan_execute"):
            results += await asyncio.gather(*(chat(client, model, mode) for model in MODELS))
        Path(__file__).with_name("live-results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2))

if __name__ == "__main__": asyncio.run(main())
