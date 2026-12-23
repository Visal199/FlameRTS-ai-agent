export type Doc = {
  id: number; name: string; size: number; shared: boolean; mine: boolean;
  status: "processing" | "ready" | "failed"; error: string | null; created_at: string;
};
export type MadeFile = { id: number; name: string; size: number; created_at: string };
export type Source = {
  n: number; part_id: number; start: number; end: number; document: string; location: string; document_id: number | null;
};
export type Step = {
  id: string; tool: string; label: string; detail: string; state: "running" | "done" | "failed";
  file?: { file_id: number; name: string; size: number };
};
export type Turn = {
  id?: number; question: string; answer: string; status: "running" | "done" | "stopped" | "failed";
  error: string | null; steps: Step[]; sources: Source[];
};
export type Chat = { id: number; title: string };
export type Part = { document_id: number; document: string; location: string; blocks: string[] };
export type Event =
  | { type: "start"; conversation_id: number; title: string; turn_id: number }
  | { type: "text"; text: string }
  | { type: "source"; source: Source }
  | { type: "step"; step: Step }
  | { type: "end"; status: Turn["status"]; error: string | null };

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function check(r: Response) {
  if (r.ok) return r;
  let message = "The server had a problem. Try again.";
  try {
    const { detail } = await r.json();
    if (typeof detail === "string") message = detail;
    else if (Array.isArray(detail)) message = "Check what you entered and try again.";
  } catch { /* not JSON */ }
  if (r.status === 401) window.dispatchEvent(new CustomEvent("signed-out"));
  throw new ApiError(r.status, message);
}

async function send(method: string, path: string, body?: unknown, signal?: AbortSignal) {
  let r: Response;
  try {
    r = await fetch("/api" + path, {
      method, signal,
      headers: body !== undefined && !(body instanceof FormData) ? { "Content-Type": "application/json" } : undefined,
      body: body instanceof FormData ? body : body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    if (signal?.aborted) throw e;
    throw new ApiError(0, "Could not reach the server. Check your connection and try again.");
  }
  return check(r);
}

export const get = async <T,>(path: string): Promise<T> => (await send("GET", path)).json();
export const post = async <T,>(path: string, body?: unknown): Promise<T> => (await send("POST", path, body)).json();
export const patch = async <T,>(path: string, body: unknown): Promise<T> => (await send("PATCH", path, body)).json();
export const remove = (path: string) => send("DELETE", path);

export async function ask(text: string, conversationId: number | null, signal: AbortSignal, on: (e: Event) => void) {
  const r = await send("POST", "/ask", { text, conversation_id: conversationId }, signal);
  const reader = r.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return;
    buffer += value;
    const events = buffer.split("\n\n");
    buffer = events.pop()!;
    for (const e of events) if (e.startsWith("data: ")) on(JSON.parse(e.slice(6)));
  }
}

export const fileSize = (n: number) =>
  n < 1024 ? `${n} B` : n < 1024 ** 2 ? `${Math.round(n / 1024)} KB` : `${(n / 1024 ** 2).toFixed(1)} MB`;
export const day = (iso: string) =>
  new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
