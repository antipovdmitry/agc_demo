import { estTokens, type LedgerBlock, type RunnerCheck, type SystemPrompt } from "./tools";

// Лента контекста — то, что уйдёт в модель на следующем такте.
//
// Главное, что она показывает: контекст это не «промпт», а список блоков,
// который растёт от каждого вызова инструмента. Системная часть и схемы тулов
// повторяются в КАЖДОМ вызове целиком, история только прибавляется — отсюда и
// берётся счёт за prefill.

const KIND_LABEL: Record<string, string> = {
  question: "запрос пользователя",
  decision: "решение модели",
  observation: "наблюдение — результат инструмента",
};

interface Props {
  system: SystemPrompt | null;
  blocks: LedgerBlock[];
  lastId: number | null;
  onRemove: (id: number) => void;
  onClear: () => void;
}

export function ContextLedger({ system, blocks, lastId, onRemove, onClear }: Props) {
  const systemTokens = system?.blocks.reduce((s, b) => s + b.tokens, 0) ?? 0;
  const restTokens = blocks.reduce((s, b) => s + estTokens(b.text), 0);
  return (
    <div className="lab-panel">
      <div className="lab-step-title">Контекст — что уйдёт в модель</div>
      <div className="tl-totals">
        <span>блоков: {blocks.length + 1}</span>
        <span>всего ~{systemTokens + restTokens} токенов</span>
        <span>из них system + схемы тулов: ~{systemTokens} в каждом вызове</span>
        <button type="button" className="ghost" onClick={onClear}>
          ✕ Очистить историю
        </button>
      </div>

      <div className="tl-blocks">
        <div className="tl-block tl-k-protocol">
          <div className="tl-block-head">
            <span>system — слой НАД лентой, не реплика в ней</span>
            <span>~{systemTokens} токенов</span>
          </div>
          <pre className="ctx-msg-body">{system?.prompt ?? "(промпт не загружен)"}</pre>
        </div>

        {blocks.map((b) => (
          <div
            key={b.id}
            className={`tl-block tl-k-${b.kind}${b.id === lastId ? " tl-block-new" : ""}`}
          >
            <div className="tl-block-head">
              <span>
                {b.role} · {KIND_LABEL[b.kind]}
                {b.tool ? ` · ${b.tool}` : ""}
              </span>
              <span>
                ~{estTokens(b.text)} токенов
                <button
                  type="button"
                  className="tl-x"
                  title="убрать блок из контекста"
                  onClick={() => onRemove(b.id)}
                >
                  ✕
                </button>
              </span>
            </div>
            <pre className="ctx-msg-body">{b.text}</pre>
          </div>
        ))}
      </div>

      <div className="lab-hint">
        Блоки можно удалять: контекст — это список, которым владеешь ты, а не
        история, которую кто-то ведёт за тебя. Модель между вызовами не помнит
        ничего.
      </div>
    </div>
  );
}

// Что раннер сделал с аргументами: то же правило (registry.split_args), по
// которому они фильтруются на самом деле. Модель просит вызов — исполняет код.
export function RunnerPanel({
  check,
  accepted,
  dropped,
}: {
  check?: RunnerCheck | null;
  accepted?: Record<string, unknown>;
  dropped?: Record<string, unknown>;
}) {
  const acc = check?.accepted ?? accepted ?? {};
  const drop = check?.dropped ?? dropped ?? {};
  return (
    <div className="tl-runner">
      {check && (
        <>
          <span className={check.known ? "tl-chip-ok" : "tl-chip-bad"}>
            {check.known ? "✓ тул есть в реестре" : "✕ такого тула нет"}
          </span>
          <span className={check.allowed ? "tl-chip-ok" : "tl-chip-bad"}>
            {check.allowed ? "✓ входит в срез" : "✕ вне среза этого агента"}
          </span>
        </>
      )}
      <span className="tl-chip-ok">принято: {JSON.stringify(acc)}</span>
      <span className={Object.keys(drop).length ? "tl-chip-bad" : ""}>
        отброшено: {JSON.stringify(drop)}
      </span>
    </div>
  );
}
