import { estTokens, type ToolInfo } from "./tools";

// Реестр инструментов: контракт каждого тула и его исходник.
// Здесь же видно цену тула в токенах — сколько он добавляет в КАЖДЫЙ вызов
// модели, пока стоит галочка. Это и есть «tool-spam» со слайда урока 2, только
// в числах.

interface Props {
  tools: ToolInfo[];
  selected: string[];
  overrides: Record<string, string>;
  onToggle: (name: string) => void;
  onDescribe: (name: string, description: string) => void;
  onReset: (name: string) => void;
}

export function ToolCatalog({
  tools,
  selected,
  overrides,
  onToggle,
  onDescribe,
  onReset,
}: Props) {
  return (
    <div className="lab-panel">
      <div className="lab-step-title">
        Реестр инструментов · agent/tools/registry.py
      </div>
      {tools.length === 0 && (
        <div className="lab-hint">Реестр пуст — агент не отвечает?</div>
      )}
      {tools.map((t) => {
        const description = overrides[t.name] ?? t.description;
        const on = selected.includes(t.name);
        // Строка ровно в том виде, в каком тул попадёт в системный промпт.
        const line = `- ${t.signature} — ${description}`;
        return (
          <div key={t.name} className={`tl-tool${on ? " tl-tool-on" : ""}`}>
            <div className="tl-tool-head">
              <label className="tl-tool-pick">
                <input
                  type="checkbox"
                  checked={on}
                  onChange={() => onToggle(t.name)}
                />
                <code className="tool-sig">{t.signature}</code>
              </label>
              {/* Цена честная только пока галочка стоит: выключенный тул в
                  промпт не попадает и в вызов не уходит, поэтому подпись для
                  него — гипотетическая, а не «уже происходит». */}
              <span className="tl-cost">
                ~{estTokens(line)} токенов {on ? "в каждом вызове" : "если включить"}
              </span>
            </div>

            <label className="tl-field">
              description — по нему модель решает, КОГДА звать тул
              <textarea
                className="input tl-desc"
                rows={2}
                value={description}
                onChange={(e) => onDescribe(t.name, e.target.value)}
              />
            </label>
            {overrides[t.name] !== undefined && (
              <button type="button" className="ghost" onClick={() => onReset(t.name)}>
                ↺ вернуть описание из реестра
              </button>
            )}

            <div className="lab-hint">
              params:{" "}
              {t.params.length === 0
                ? "нет"
                : t.params
                    .map((p) => `${p.name}:${p.type}${p.default ? `=${p.default}` : ""}`)
                    .join(", ")}
              {" · "}returns: в реестре не описан — модель его не видит
            </div>
            {t.doc && <div className="lab-hint">докстринг: {t.doc}</div>}

            <details className="tl-source">
              <summary>
                ▸ код · {t.file}:{t.line}
              </summary>
              <pre className="ctx-msg-body">{t.source}</pre>
            </details>
          </div>
        );
      })}
    </div>
  );
}
