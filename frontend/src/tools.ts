// Контракты страницы /tools и помощники к ней. Всё, что не рисует, — здесь,
// чтобы компоненты остались про разметку.

export interface ToolParam {
  name: string;
  type: string;
  default: string;
}

export interface ToolInfo {
  name: string;
  description: string;
  params: ToolParam[];
  signature: string;
  doc: string;
  file: string;
  line: number;
  source: string;
}

export interface PromptBlock {
  kind: "user_prompt" | "protocol" | "tools";
  text: string;
  tokens: number;
}

export interface SystemPrompt {
  prompt: string;
  blocks: PromptBlock[];
}

// Блок ленты контекста. kind нужен только для раскраски и подписи — в модель
// уходят одни role/text, как и в обычном диалоге.
export type BlockKind = "question" | "decision" | "observation";

export interface LedgerBlock {
  id: number;
  role: "user" | "assistant";
  kind: BlockKind;
  text: string;
  tool?: string;
}

export interface RunnerCheck {
  tool: string;
  known: boolean;
  allowed: boolean;
  accepted: Record<string, unknown>;
  dropped: Record<string, unknown>;
}

export interface CallResult {
  ok: boolean;
  data: unknown;
  error: string | null;
  accepted: Record<string, unknown>;
  dropped: Record<string, unknown>;
  observation: string;
}

export interface StepResult {
  raw: string;
  estimated?: boolean;
  reasoning?: string;
  decision: Record<string, unknown> | null;
  parse_ok: boolean;
  kind: string;
  check: RunnerCheck | null;
  tin: number;
  tout: number;
}

// Та же грубая оценка, что в агенте (agent/agent.py::_est_tokens): ~4 символа
// на токен. Повторена один в один, чтобы числа на странице сходились с тем, что
// агент показывает в чате. Точные токены приходят вместе с тактом модели.
export function estTokens(text: string): number {
  return Math.max(1, Math.floor(text.length / 4));
}

// Пустое поле формы означает «не передавать параметр вовсе», а не «передать
// пустую строку»: у тула есть значения по умолчанию, и их видно в сигнатуре.
export function castArg(param: ToolParam, raw: string): unknown {
  if (raw.trim() === "") return undefined;
  if (param.type.startsWith("int") || param.type.startsWith("float")) {
    return Number(raw);
  }
  if (param.type.startsWith("bool")) return raw === "true";
  return raw;
}

async function rpc<T>(url: string, body: unknown): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = (await res.json()) as T & { error?: string };
  if (!res.ok) throw new Error(data.error ?? `Ошибка ${res.status}`);
  return data;
}

export async function fetchCatalog(): Promise<ToolInfo[]> {
  const res = await fetch("/api/tools");
  const data = (await res.json()) as { tools?: ToolInfo[]; error?: string };
  if (!res.ok || data.error) throw new Error(data.error ?? `Ошибка ${res.status}`);
  return data.tools ?? [];
}

export async function fetchPrompt(
  tools: string[],
  overrides: Record<string, string>,
  protocol: "react" | "plan",
): Promise<SystemPrompt> {
  const d = await rpc<SystemPrompt & { error?: string }>("/api/tools/prompt", {
    tools,
    overrides,
    protocol,
  });
  if (d.error) throw new Error(d.error);
  return d;
}

export async function callTool(
  tool: string,
  args: Record<string, unknown>,
  allowed: string[],
): Promise<CallResult> {
  const d = await rpc<CallResult & { error?: string | null }>("/api/tools/call", {
    tool,
    arguments: args,
    allowed,
  });
  // Внимание: d.error здесь — это НЕ сбой транспорта, а поле конверта
  // {ok, data, error} самого инструмента. Ошибка тула — часть его контракта, и
  // она должна доехать до ленты контекста, а не превратиться в исключение.
  // Признак того, что агент вообще не ответил, — отсутствие observation.
  if (d.observation === undefined) throw new Error(d.error ?? "агент не ответил");
  return d;
}

export async function modelStep(
  messages: { role: string; content: string }[],
  tools: string[],
  model: string,
  temperature: number | undefined,
  topP: number | undefined,
  reasoningEffort?: string,
): Promise<StepResult> {
  const d = await rpc<StepResult & { error?: string }>("/api/tools/step", {
    messages,
    tools,
    model,
    temperature,
    top_p: topP,
    reasoning_effort: reasoningEffort,
  });
  if (d.raw === undefined) throw new Error(d.error ?? "агент не ответил");
  return d;
}
