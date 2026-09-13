import { useEffect, useState } from "react";

// Статус сервиса векторизации: готова ли модель эмбеддера и жива ли Chroma.
// Используется на обеих страницах полигона (/vector и /memory).
export interface Health {
  model: string;
  device?: string;
  // Префиксы, с которыми эмбеддер кодирует документ и запрос — приходят из
  // /health, чтобы UI не врал после смены модели в docker-compose.
  doc_prefix?: string;
  query_prefix?: string;
  model_ready: boolean;
  model_loading: boolean;
  model_error: string | null;
  dim: number | null;
  chroma_ok: boolean;
  chroma_error?: string;
  error?: string;
}

// Опрашивает /api/vector/health раз в 3 секунды, пока всё не станет зелёным.
// При первом запуске веса скачиваются с Hugging Face — без этого опроса
// пользователь жал бы кнопки в пустоту.
export function useEmbedderHealth(): Health | null {
  const [health, setHealth] = useState<Health | null>(null);

  useEffect(() => {
    let stopped = false;
    let timer: number | undefined;

    async function poll() {
      let ok = false;
      try {
        const res = await fetch("/api/vector/health", { signal: AbortSignal.timeout(10000) });
        const data = (await res.json()) as Health;
        if (stopped) return;
        setHealth(data);
        ok = Boolean(data.model_ready && data.chroma_ok);
      } catch {
        if (!stopped) setHealth({ model: "", model_ready: false, model_loading: false, model_error: null, dim: null, chroma_ok: false, error: "Не удалось проверить эмбеддер: backend недоступен" });
      }
      if (!stopped) timer = window.setTimeout(poll, ok ? 15000 : 3000);
    }

    poll();
    return () => {
      stopped = true;
      if (timer !== undefined) clearTimeout(timer);
    };
  }, []);

  return health;
}

export function EmbedderStatus({ health }: { health: Health | null }) {
  if (!health) return <div className="lab-warn">Проверяю эмбеддер…</div>;
  if (health.error) return <div className="db-error">{health.error}</div>;
  if (health.model_error)
    return <div className="db-error">Эмбеддер не загрузился: {health.model_error}</div>;
  if (!health.model_ready)
    return (
      <div className="lab-warn">
        ⏳ Модель {health.model} ещё грузится (первый запуск скачивает веса с
        Hugging Face — это нормально)…
      </div>
    );
  if (!health.chroma_ok)
    return <div className="db-error">Chroma недоступна: {health.chroma_error}</div>;
  return (
    <div className="db-sync">
      Эмбеддер <b>{health.model}</b> готов · размерность вектора {health.dim} ·
      префиксы <code>{health.doc_prefix}</code>/<code>{health.query_prefix}</code> ·
      Chroma ok
    </div>
  );
}
