import { useEffect, useRef, useState } from "react";
import { ToolCatalog } from "./ToolCatalog";
import { ContextLedger, RunnerPanel } from "./ContextLedger";
import {
  fetchCatalog,
  fetchPrompt,
  callTool,
  castArg,
  modelStep,
  type ToolInfo,
  type PromptBlock,
  type SystemPrompt,
  type CallResult,
  type LedgerBlock,
  type BlockKind,
  type StepResult,
} from "./tools";
import { MODELS, modelLabel } from "./models";

// Страница /tools — полигон инструментов.
//
// Цикл агента разобран на такты, и каждый такт запускается отдельной кнопкой:
// набор тулов → системный промпт → решение модели → проверка раннером →
// исполнение → наблюдение в контексте. Контекстом владеет ЭТА страница, а не
// агент: ровно как в уроке 1, где память — это список messages, который
// собираешь сам.

const BLOCK_LABEL: Record<string, string> = {
  user_prompt: "системный промпт стенда (⚙ на главной)",
  protocol: "протокол режима",
  tools: "схемы инструментов",
  question: "запрос пользователя",
  decision: "решение модели",
  observation: "наблюдение — результат инструмента",
};

// Финальный ответ модели — не всегда строка: слабая модель регулярно
// возвращает answer объектом ({"type":"final","answer":{...}}). String(объект)
// даёт мусорный "[object Object]", который потом едет в модель следующим
// тактом, — поэтому объект превращаем в читаемый JSON, а не приводим типом.
function answerText(answer: unknown, raw: string): string {
  if (answer === undefined || answer === null) return raw;
  if (typeof answer === "string") return answer;
  try {
    return JSON.stringify(answer, null, 2);
  } catch {
    return String(answer);
  }
}

// Заголовок карточки такта: что показать вместо "type=...". В режиме ReAct это
// буквально поле type из решения модели. В режиме Plan-Execute у ответа другой
// контракт — {"steps":[...]} без type вообще, — поэтому вместо чужого поля
// показываем то, что там ЕСТЬ на самом деле: число шагов плана.
function stepKindLabel(step: StepResult, protocol: "react" | "plan"): string {
  if (protocol === "plan") {
    const steps = step.decision?.steps;
    return Array.isArray(steps) ? `шагов в плане=${steps.length}` : "план: не распознан";
  }
  return `type=${step.kind || "—"}`;
}

function LessonMap() {
  return (
    <details className="lab-panel">
      <summary className="lab-step-title">Что тут потрогать — по урокам</summary>
      <div className="lab-hint">
        <p>
          <b>Урок 1.</b> Контекст — это список, который собираешь ты: положи
          вопрос, выполни вызов, убери блок крестиком. Модель между тактами не
          помнит ничего. Переключатель протокола показывает, что ReAct и
          Plan-Execute — это текст в system плюс форма цикла.
        </p>
        <p>
          <b>Урок 2.</b> Галочки — срез реестра: видно цену каждого тула в
          токенах и то, что схемы уходят в КАЖДЫЙ вызов. Панель раннера отвечает
          на вопрос, что происходит с аргументами, которых у тула нет. Правка
          description меняет выбор модели без перезапуска агента. Счётчик сбоев
          формата — готовая таблица для замера по моделям.
        </p>
        <p>
          <b>Урок 3.</b> Твой memory_search появится здесь сам, как только
          окажется в реестре. Позови его заведомо мусорным запросом и посмотри,
          что retrieve всё равно вернёт top-k.
        </p>
      </div>
    </details>
  );
}

function SystemPanel({
  system,
  protocol,
  onProtocol,
}: {
  system: SystemPrompt | null;
  protocol: "react" | "plan";
  onProtocol: (p: "react" | "plan") => void;
}) {
  const total = system?.blocks.reduce((s, b) => s + b.tokens, 0) ?? 0;
  return (
    <div className="lab-panel">
      <div className="lab-step-title">
        Системный промпт — то, что реально уйдёт модели
      </div>
      <div className="lab-row">
        <label className="tl-arg">
          протокол
          <select
            value={protocol}
            onChange={(e) => onProtocol(e.target.value as "react" | "plan")}
          >
            <option value="react">ReAct</option>
            <option value="plan">Plan-Execute</option>
          </select>
        </label>
        <span className="tl-cost">
          ~{total} токенов — и они уходят в КАЖДЫЙ вызов
        </span>
      </div>
      <div className="lab-hint">
        В режиме Plan-Execute «Шаг модели» строит план целиком, а шаги плана ты
        выполняешь по одному теми же кнопками. Набор инструментов при этом тот
        же — меняется только текст протокола и форма цикла.
      </div>
      <div className="tl-blocks">
        {(system?.blocks ?? []).map((b: PromptBlock, i) => (
          <div key={i} className={`tl-block tl-k-${b.kind}`}>
            <div className="tl-block-head">
              <span>{BLOCK_LABEL[b.kind] ?? b.kind}</span>
              <span>~{b.tokens} токенов</span>
            </div>
            <pre className="ctx-msg-body">{b.text || "(пусто)"}</pre>
          </div>
        ))}
      </div>
      <div className="lab-hint">
        Разница между ReAct и Plan-Execute — это текст выше и форма цикла, а не
        разные модели и не разный код инструментов.
      </div>
    </div>
  );
}

export default function ToolsLab() {
  const [tools, setTools] = useState<ToolInfo[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [overrides, setOverrides] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [protocol, setProtocol] = useState<"react" | "plan">("react");
  const [system, setSystem] = useState<SystemPrompt | null>(null);

  const nextId = useRef(1);
  const [blocks, setBlocks] = useState<LedgerBlock[]>([]);
  const [lastId, setLastId] = useState<number | null>(null);
  const [question, setQuestion] = useState("сколько открытых issues в репозитории?");
  const [callName, setCallName] = useState("");
  const [callArgs, setCallArgs] = useState<Record<string, string>>({});
  const [extraName, setExtraName] = useState("");
  const [extraValue, setExtraValue] = useState("");
  const [callResult, setCallResult] = useState<CallResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [model, setModel] = useState(MODELS[0]);
  const [temperature, setTemperature] = useState("");
  const [topP, setTopP] = useState("");
  const [step, setStep] = useState<StepResult | null>(null);
  const [executedPlanSteps, setExecutedPlanSteps] = useState<number[]>([]);
  const [reasoningEffort, setReasoningEffort] = useState("low");
  const [stepCount, setStepCount] = useState(0);
  const [parseFails, setParseFails] = useState(0);
  // Промпт устарел: поднимается в тех же зависимостях, что и дебаунс ниже, и
  // снимается только после успешного ответа fetchPrompt. Пока флаг поднят,
  // «Шаг модели» заблокирован — иначе можно щёлкнуть галочку и в те же 250 мс
  // такта успеть отправить модели старый system.prompt вместе с новым selected
  // в роли allowed: ученик увидит несовпадение промпта и среза и не поймёт,
  // откуда оно.
  const [promptStale, setPromptStale] = useState(false);

  useEffect(() => {
    fetch("/api/system-prompt").then((r) => r.json()).then((d) => {
      if (d.default_model) setModel(d.default_model);
      if (d.reasoning_effort) setReasoningEffort(d.reasoning_effort);
    }).catch((e) => setError(String(e)));
    fetchCatalog()
      .then((list) => {
        setTools(list);
        // По умолчанию включены все — так страница сразу показывает рабочий
        // набор, а снятие галочек становится осознанным экспериментом.
        setSelected(list.map((t) => t.name));
      })
      .catch((e) => setError(String(e)));
  }, []);

  // Системный промпт живой: срез тулов, подмены описаний и протокол собираются
  // в него на стороне агента — той же функцией, что работает в чате. Задержка
  // нужна, чтобы правка description не била в бекенд на каждую букву.
  useEffect(() => {
    // Гонка устаревшего ответа: если юзер быстро щёлкает галочку несколько раз,
    // то более старый запрос может прийти ответом позже, чем новый. Флаг
    // следит, что мы применяем результаты только актуального запроса. Без этой
    // защиты панель иногда показывает числа от прошлого набора инструментов,
    // что учит неправильному.
    let cancelled = false;
    // Поднимаем сразу, в тех же зависимостях, что и весь эффект: с этого
    // момента текущий system.prompt уже не гарантированно соответствует
    // selected/protocol, и «Шаг модели» должен об этом знать.
    setPromptStale(true);
    const id = setTimeout(() => {
      fetchPrompt(selected, overrides, protocol)
        .then((result) => {
          if (!cancelled) {
            setSystem(result);
            setPromptStale(false);
          }
        })
        .catch((e) => {
          if (!cancelled) {
            setError(String(e));
            setSystem(null); // устаревший промпт нельзя отправлять с новым срезом
            setPromptStale(true);
          }
        });
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(id);
    };
  }, [selected, overrides, protocol]);

  function toggle(name: string) {
    setSelected((prev) =>
      prev.includes(name) ? prev.filter((n) => n !== name) : [...prev, name],
    );
  }

  function describe(name: string, description: string) {
    setOverrides((prev) => ({ ...prev, [name]: description }));
  }

  function resetDescription(name: string) {
    setOverrides((prev) => {
      const next = { ...prev };
      delete next[name];
      return next;
    });
  }

  // id блока — простой счётчик в ref: он нужен только для удаления и подсветки.
  // Именно ref, а не длина списка: блоки можно удалять, и id тогда начали бы
  // повторяться. И считать его внутри setBlocks нельзя — в StrictMode апдейтер
  // вызывается дважды.
  function push(role: "user" | "assistant", kind: BlockKind, text: string, tool?: string) {
    const id = nextId.current++;
    setBlocks((prev) => [...prev, { id, role, kind, text, tool }]);
    setLastId(id);
  }

  function removeBlock(id: number) {
    setBlocks((prev) => prev.filter((b) => b.id !== id));
  }

  async function runManualCall() {
    if (!callName || busy) return;
    setBusy(true);
    setError("");
    try {
      const tool = tools.find((t) => t.name === callName);
      const args: Record<string, unknown> = {};
      for (const p of tool?.params ?? []) {
        const value = castArg(p, callArgs[p.name] ?? "");
        if (value !== undefined) args[p.name] = value;
      }
      // Лишний аргумент вводится руками специально: на нём видно, что раннер
      // выбрасывает всё, чего нет в контракте тула (вопрос из домашки урока 2).
      if (extraName.trim()) args[extraName.trim()] = extraValue;

      const res = await callTool(callName, args, selected);
      setCallResult(res);
      push("user", "observation", res.observation, callName);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  // Контекст для модели собирается ровно так же, как в run_react: system первым
  // сообщением, дальше лента как есть.
  function contextForModel() {
    return [
      { role: "system", content: system?.prompt ?? "" },
      ...blocks.map((b) => ({ role: b.role, content: b.text })),
    ];
  }

  async function doStep() {
    if (busy || !system || promptStale) return;
    setBusy(true);
    setError("");
    try {
      const num = (v: string) => (v.trim() === "" ? undefined : Number(v));
      const res = await modelStep(
        contextForModel(),
        selected,
        model,
        num(temperature),
        num(topP),
        reasoningEffort,
      );
      setStep(res);
      setExecutedPlanSteps([]);
      setStepCount((n) => n + 1);
      // Сбой формата протокол-зависимый: у ReAct контракт — {"type": "tool_call"|"final", ...},
      // и правильный ответ обязан иметь один из этих type. У Plan-Execute контракт
      // ДРУГОЙ — {"steps":[...]} без ключа type вообще (см. PLAN_PROTOCOL в
      // agent/agent.py), поэтому там res.kind пустой ПО КОНТРАКТУ, а не по ошибке
      // модели. Если мерить план тем же условием, что и ReAct, каждый безупречно
      // разобранный план считался бы сбоем — ровно то, чего просит не делать
      // домашка урока 2.
      const wellFormed =
        protocol === "plan"
          ? Array.isArray(res.decision?.steps)
          : res.kind === "tool_call" || res.kind === "final";
      if (!res.parse_ok || !wellFormed) {
        setParseFails((n) => n + 1);
      }
      // Финальный ответ — это конец цикла, его кладём в ленту сразу.
      if (res.kind === "final") {
        push("assistant", "decision", res.raw);
      }
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  // Исполнение решения модели — отдельным действием, и это не украшение:
  // модель только ПРОСИТ вызов, выполняет его код. В ленту уходит и решение,
  // и наблюдение — ровно та пара сообщений, которую добавляет run_react.
  async function executeDecision(
    tool: string,
    args: Record<string, unknown>,
    raw: string,
    planIndex?: number,
  ) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const res = await callTool(tool, args, selected);
      if (planIndex === undefined || executedPlanSteps.length === 0) {
        push("assistant", "decision", raw, tool);
      }
      push("user", "observation", res.observation, tool);
      if (planIndex === undefined) setStep(null);
      else setExecutedPlanSteps((prev) => [...prev, planIndex]);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="db-page">
      <header className="topbar">
        <h1 className="title">Инструменты · полигон вызова</h1>
        <div className="topbar-actions">
          <a className="ghost" href="/">
            ← К чату
          </a>
          <a className="ghost" href="/db">
            ⛁ БД
          </a>
          <a className="ghost" href="/vector">
            ≋ Векторы
          </a>
          <a className="ghost" href="/memory">
            ✦ Chroma
          </a>
        </div>
      </header>

      <div className="lab-body">
        {error && <div className="db-error">{error}</div>}

        <LessonMap />

        <fieldset disabled={busy} className="lab-controls">
        <ToolCatalog
          tools={tools}
          selected={selected}
          overrides={overrides}
          onToggle={toggle}
          onDescribe={describe}
          onReset={resetDescription}
        />

        <SystemPanel system={system} protocol={protocol} onProtocol={(p) => { setProtocol(p); setStep(null); setExecutedPlanSteps([]); }} />
        </fieldset>

        <div className="lab-panel">
          <div className="lab-step-title">Ручной вызов — без модели</div>
          <div className="lab-row">
            <select
              value={callName}
              onChange={(e) => {
                setCallName(e.target.value);
                setCallArgs({});
                setCallResult(null);
              }}
            >
              <option value="">— выбери инструмент —</option>
              {tools
                .filter((t) => selected.includes(t.name))
                .map((t) => (
                  <option key={t.name} value={t.name}>
                    {t.name}
                  </option>
                ))}
            </select>
          </div>

          <div className="tl-args">
            {(tools.find((t) => t.name === callName)?.params ?? []).map((p) => (
              <label key={p.name} className="tl-arg">
                {p.name}:{p.type}
                <input
                  className="input"
                  placeholder={p.default || "—"}
                  value={callArgs[p.name] ?? ""}
                  onChange={(e) =>
                    setCallArgs((prev) => ({ ...prev, [p.name]: e.target.value }))
                  }
                />
              </label>
            ))}
            <label className="tl-arg">
              лишний аргумент (имя)
              <input
                className="input"
                placeholder="напр. foo"
                value={extraName}
                onChange={(e) => setExtraName(e.target.value)}
              />
            </label>
            <label className="tl-arg">
              его значение
              <input
                className="input"
                value={extraValue}
                onChange={(e) => setExtraValue(e.target.value)}
              />
            </label>
            <button
              type="button"
              className="save"
              onClick={runManualCall}
              disabled={!callName || busy}
            >
              {busy ? "Вызываю…" : "Вызвать"}
            </button>
          </div>

          {callResult && (
            <div className={`tool-card ${callResult.ok ? "tool-ok" : "tool-err"}`}>
              <div className="tool-card-head">
                <code>{callName}</code>
                <span>{callResult.ok ? "ok: true" : `ok: false — ${callResult.error}`}</span>
              </div>
              <RunnerPanel accepted={callResult.accepted} dropped={callResult.dropped} />
              <pre className="tool-card-body tl-raw">
                {JSON.stringify(callResult.data, null, 2)}
              </pre>
            </div>
          )}

          <div className="lab-hint">
            Результат сразу уходит в контекст — рост контекста и есть плата за
            вызов инструмента. Ошибка тула тоже уходит: {"{ok: false, error}"} —
            часть контракта, по ней модель может исправиться.
          </div>
        </div>

        <div className="lab-panel">
          <div className="lab-step-title">Запрос пользователя</div>
          <div className="lab-row">
            <input
              className="input mem-query"
              value={question}
              onChange={(e) => setQuestion(e.target.value)}
            />
            <button
              type="button"
              className="ghost"
              onClick={() => question.trim() && push("user", "question", question.trim())}
            >
              + Положить в контекст
            </button>
          </div>
        </div>

        <div className="lab-panel">
          <div className="lab-step-title">Шаг модели — один вызов LLM над лентой</div>
          <div className="lab-row">
            <select value={model} disabled={busy} onChange={(e) => setModel(e.target.value)}>
              {[...new Set([model, ...MODELS])].map((m) => (
                <option key={m} value={m}>
                  {modelLabel(m)}
                </option>
              ))}
            </select>
            <label className="tl-arg">
              Reasoning
              <select value={reasoningEffort} disabled={busy} onChange={(e) => setReasoningEffort(e.target.value)}>
                <option value="low">low · быстрее</option>
                <option value="high">high · подробнее</option>
                <option value="default">по умолчанию провайдера</option>
              </select>
            </label>
            <label className="tl-arg">
              temperature
              <input
                className="input"
                placeholder="по умолчанию"
                value={temperature}
                onChange={(e) => setTemperature(e.target.value)}
              />
            </label>
            <label className="tl-arg">
              top_p
              <input
                className="input"
                placeholder="по умолчанию"
                value={topP}
                onChange={(e) => setTopP(e.target.value)}
              />
            </label>
            <button
              type="button"
              className="save"
              onClick={doStep}
              disabled={busy || !system || promptStale}
              title={
                promptStale
                  ? "промпт под новый срез тулов ещё обновляется — секунда, не зависание"
                  : undefined
              }
            >
              {busy ? "Думает…" : promptStale ? "Промпт обновляется…" : "Шаг модели"}
            </button>
          </div>

          <div className="tl-counters">
            <span>тактов: {stepCount}</span>
            <span>сбоев формата: {parseFails}</span>
            {step && (
              <span>
                {step.estimated ? "оценка токенов ≈" : "usage провайдера"}: in {step.tin} / out {step.tout}
              </span>
            )}
          </div>

          {step && (
            <div className="tool-card">
              <div className="tool-card-head">
                <span>сырой ответ модели</span>
                <span className={step.parse_ok ? "tl-chip-ok" : "tl-chip-bad"}>
                  {step.parse_ok
                    ? `_parse_json: ok, ${stepKindLabel(step, protocol)}`
                    : "_parse_json: не разобрал"}
                </span>
              </div>
              <pre className="tool-card-body tl-raw">{step.raw || "(пусто)"}</pre>
              {step.kind === "final" && <div className="lab-hint">Ответ: {answerText(step.decision?.answer, step.raw)}</div>}
              {step.reasoning && <details><summary>Reasoning провайдера</summary><pre className="ctx-out">{step.reasoning}</pre></details>}

              {step.kind === "tool_call" && step.check && (
                <>
                  <RunnerPanel check={step.check} />
                  <div className="lab-row">
                    <button
                      type="button"
                      className="save"
                      disabled={busy || !step.check.known || !step.check.allowed}
                      onClick={() =>
                        executeDecision(
                          step.check!.tool,
                          (step.decision?.arguments as Record<string, unknown>) ?? {},
                          step.raw,
                        )
                      }
                    >
                      ▶ Выполнить вызов
                    </button>
                    <span className="lab-hint">
                      Пока не нажал — не выполнено. Модель попросила, решает код.
                    </span>
                  </div>
                </>
              )}

              {protocol === "plan" && Array.isArray(step.decision?.steps) && (
                <div className="tl-blocks">
                  <div className="lab-hint">
                    План составлен ОДНИМ вызовом и дальше не меняется. Шаги ниже
                    исполняет рантайм — модель в этом уже не участвует.
                  </div>
                  {(step.decision!.steps as Record<string, unknown>[])
                    // Слабая модель регулярно возвращает null/undefined в массиве шагов —
                    // полигон обязан это пережить, не гасят страницу при сломанном выводе.
                    .filter((s) => s && typeof s === "object")
                    .map((s, renderedIndex) => (
                      <div key={renderedIndex} className="tl-block tl-k-decision">
                        <div className="tl-block-head">
                          <span>
                            шаг {renderedIndex + 1}: {String(s.goal ?? "")}
                          </span>
                          <button
                            type="button"
                            className="ghost"
                            disabled={busy || executedPlanSteps.includes(renderedIndex)}
                            onClick={() =>
                              executeDecision(
                                String(s.tool ?? ""),
                                (s.arguments as Record<string, unknown>) ?? {},
                                step.raw,
                                renderedIndex,
                              )
                            }
                          >
                            {executedPlanSteps.includes(renderedIndex) ? "✓ Выполнен" : "▶ Выполнить"}
                          </button>
                        </div>
                        <pre className="ctx-msg-body">{JSON.stringify(s)}</pre>
                      </div>
                    ))}
                </div>
              )}
            </div>
          )}

          {model === "openai/gpt-oss-20b" && protocol === "react" && <div className="lab-warn">У этой модели возможны пустые ответы в ReAct. Для демонстрации выбери DeepSeek или Qwen.</div>}
          <div className="lab-hint">
            Ограничителя шагов здесь нет намеренно: stop-condition — это твой
            цикл, и на полигоне им работаешь ты. Сколько тактов ты готов
            оплатить, столько и будет.
          </div>
        </div>

        <ContextLedger
          system={system}
          blocks={blocks}
          lastId={lastId}
          onRemove={removeBlock}
          onClear={() => {
            setBlocks([]);
            setLastId(null);
          }}
        />
      </div>
    </div>
  );
}
