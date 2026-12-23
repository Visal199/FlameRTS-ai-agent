import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { fileSize, get, post, type Doc, type Part, type Source, type Turn } from "./api";
import { TYPES } from "./Library";
import { Markdown } from "./Markdown";
import { CopyButton, Icon, IconButton, Logo } from "./ui";

const IDEAS = [
  ["Summarize", "my newest document in five points"],
  ["Compare", "two of my documents and list where they disagree"],
  ["Write a Word report", "from my documents, with sources"],
  ["Build an Excel file", "of the key figures, with totals"],
];

// Attached files are named at the end of the question, so the model knows which documents are meant.
const ATTACHED = /\n\nAttached: (.+)$/;

function Answer({ turn, open, retry }: { turn: Turn; open: (s: Source) => void; retry?: () => void }) {
  const running = turn.status === "running";
  const active = turn.steps.find((s) => s.state === "running");
  const files = turn.question.match(ATTACHED)?.[1];
  return (
    <article className="turn">
      <div className="question">
        {files && <p className="attached"><Icon name="doc" size={16} />{files}</p>}
        <p>{turn.question.replace(ATTACHED, "")}</p>
      </div>
      <div className="answer">
        <Logo size={28} />
        <div className="reply">
          {turn.steps.length > 0 && (
            <details className="steps">
              <summary className={active ? "active" : ""}>
                {active ? `${active.label}…` : `${turn.steps.length} ${turn.steps.length === 1 ? "step" : "steps"} taken`}
              </summary>
              <ol>
                {turn.steps.map((s) => (
                  <li key={s.id} className={s.state}>
                    {s.label}{s.detail && <span> {s.detail}</span>}{s.state === "failed" && <span> (didn't work)</span>}
                  </li>
                ))}
              </ol>
            </details>
          )}
          {turn.answer && <Markdown text={turn.answer} sources={turn.sources} open={open} />}
          {running && !active && (
            <p className="dots" role="status" aria-label={turn.answer ? "Writing" : "Thinking"}><i /><i /><i /></p>
          )}
          {turn.steps.filter((s) => s.file).map((s) => (
            <a key={s.id} className="made" href={`/api/files/${s.file!.file_id}/download`}>
              <Icon name="download" size={22} />
              <span><strong>{s.file!.name}</strong>Download, {fileSize(s.file!.size)}</span>
            </a>
          ))}
          {!running && turn.sources.length > 0 && (
            <ul className="sources" aria-label="Sources">
              {turn.sources.map((s) => (
                <li key={s.n}>
                  <button onClick={() => open(s)}><i className="cite">{s.n}</i> {s.document}, {s.location}</button>
                </li>
              ))}
            </ul>
          )}
          {turn.status === "stopped" && <p className="hint">Stopped before it finished.</p>}
          {turn.error && <p className="error" role="alert">{turn.error}</p>}
          {!running && (
            <div className="actions">
              {turn.answer && <CopyButton text={turn.answer.replace(/⟦\d+⟧/g, "")} />}
              {retry && <IconButton icon="retry" label="Ask again" onClick={retry} />}
            </div>
          )}
        </div>
      </div>
    </article>
  );
}

type Attachment = { key: number; name: string; id?: number; state: "uploading" | "processing" | "ready" | "failed"; error?: string };
let nextKey = 0;

export function ChatView({ turns, loading, onAsk, onStop, open }: {
  turns: Turn[]; loading: boolean; onAsk: (text: string) => void; onStop: () => void; open: (s: Source) => void;
}) {
  const [text, setText] = useState("");
  const [files, setFiles] = useState<Attachment[]>([]);
  const [away, setAway] = useState(false);
  const [over, setOver] = useState(false);
  const box = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const running = turns.at(-1)?.status === "running";
  const empty = turns.length === 0 && !loading;
  const waiting = files.some((f) => f.state === "uploading" || f.state === "processing");
  const ready = !!text.trim() && !loading && !waiting;

  const toEnd = () => { if (scroller.current) scroller.current.scrollTop = scroller.current.scrollHeight; };
  useLayoutEffect(() => { if (follow.current) toEnd(); }, [turns]);
  useLayoutEffect(() => {
    const el = box.current!;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`;
  }, [text]);

  const change = (key: number, to: Partial<Attachment>) =>
    setFiles((all) => all.map((f) => (f.key === key ? { ...f, ...to } : f)));

  function attach(list: FileList | null) {
    for (const file of list ?? []) {
      const key = nextKey++;
      setFiles((all) => [...all, { key, name: file.name, state: "uploading" }]);
      const body = new FormData();
      body.append("file", file);
      post<{ id: number }>("/documents", body)
        .then(({ id }) => change(key, { id, state: "processing" }))
        .catch((e) => change(key, { state: "failed", error: e.message }));
    }
    box.current?.focus();
  }

  const processing = files.some((f) => f.state === "processing");
  useEffect(() => {
    if (!processing) return;
    const timer = setInterval(async () => {
      let docs: Doc[];
      try { docs = await get<Doc[]>("/documents"); } catch { return; }
      setFiles((all) => all.map((f) => {
        if (f.state !== "processing") return f;
        const doc = docs.find((d) => d.id === f.id);
        return doc ? { ...f, state: doc.status, error: doc.error ?? undefined } : { ...f, state: "failed", error: "It was deleted." };
      }));
    }, 700);
    return () => clearInterval(timer);
  }, [processing]);

  function submit() {
    if (!ready || running) return;
    follow.current = true;
    const names = files.filter((f) => f.state === "ready").map((f) => f.name);
    onAsk(text.trim() + (names.length ? `\n\nAttached: ${names.join(", ")}` : ""));
    setText("");
    setFiles([]);
  }
  function key(e: KeyboardEvent) {
    // isComposing: don't send while a Thai, Chinese or Japanese keyboard is still choosing a word
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); }
  }

  return (
    <section className={empty ? "chat empty" : "chat"}
      onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setOver(true); } }}
      onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setOver(false); }}
      onDrop={(e) => { e.preventDefault(); setOver(false); attach(e.dataTransfer.files); }}>
      {empty
        ? <div className="start"><Logo size={56} /><h1>What can I help with?</h1></div>
        : (
          <div className="scroll" ref={scroller} onScroll={(e) => {
            const el = e.currentTarget;
            follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
            setAway(!follow.current);
          }}>
            <div className="column">
              {turns.map((t, i) => (
                <Answer key={t.id ?? `new-${i}`} turn={t} open={open}
                  retry={i === turns.length - 1 && !running ? () => { follow.current = true; onAsk(t.question); } : undefined} />
              ))}
            </div>
          </div>
        )}
      <div className="dock">
        {away && !empty && (
          <button type="button" className="to-end" aria-label="Go to the newest message" title="Go to the newest message"
            onClick={() => { follow.current = true; toEnd(); }}><Icon name="down" /></button>
        )}
        <form className={over ? "composer over" : "composer"} onSubmit={(e) => { e.preventDefault(); submit(); }}>
          {files.length > 0 && (
            <ul className="chips">
              {files.map((f) => (
                <li key={f.key} className={f.state}>
                  <Icon name="doc" size={16} />
                  <span>{f.name}<small>{f.state === "failed" ? f.error || "Couldn't read this file" : f.state === "ready" ? "Ready"
                    : f.state === "uploading" ? "Uploading…" : "Reading…"}</small></span>
                  <IconButton icon="close" label={`Remove ${f.name} from this message`} onClick={() => setFiles((all) => all.filter((x) => x.key !== f.key))} />
                </li>
              ))}
            </ul>
          )}
          <textarea ref={box} rows={1} autoFocus={matchMedia("(hover: hover)").matches} value={text}
            onChange={(e) => setText(e.target.value)} onKeyDown={key}
            placeholder={over ? "Drop files to attach them" : "Message FlameRTS"} aria-label="Your message" maxLength={19000} />
          <div className="tools">
            <IconButton icon="clip" label="Attach files" onClick={() => picker.current!.click()} />
            <input ref={picker} type="file" multiple accept={TYPES} hidden onChange={(e) => { attach(e.target.files); e.target.value = ""; }} />
            {running
              ? <button key="stop" type="button" className="send" aria-label="Stop" title="Stop" onClick={onStop}><i /></button>
              : <button key="send" className="send" aria-label="Send" title="Send" disabled={!ready}><Icon name="up" size={20} /></button>}
          </div>
        </form>
        {empty
          ? (
            <ul className="ideas">
              {IDEAS.map(([lead, rest]) => (
                <li key={lead}><button onClick={() => { setText(`${lead} ${rest}`); box.current!.focus(); }}><strong>{lead}</strong> {rest}</button></li>
              ))}
            </ul>
          )
          : <p className="note">FlameRTS can make mistakes. Check important answers.</p>}
      </div>
    </section>
  );
}

export function SourcePanel({ source, close }: { source: Source; close: () => void }) {
  const [part, setPart] = useState<Part | null>(null);
  const [error, setError] = useState("");
  const panel = useRef<HTMLElement>(null);

  useEffect(() => {
    let current = true;
    setPart(null);
    setError("");
    get<Part>(`/parts/${source.part_id}`).then((p) => current && setPart(p)).catch((e) => current && setError(e.message));
    return () => { current = false; };
  }, [source]);
  useEffect(() => { panel.current?.querySelector("mark")?.scrollIntoView({ block: "center" }); }, [part]);
  useEffect(() => {
    const esc = (e: globalThis.KeyboardEvent) => e.key === "Escape" && close();
    addEventListener("keydown", esc);
    return () => removeEventListener("keydown", esc);
  }, [close]);

  return (
    <aside className="reader" ref={panel} aria-label="Source">
      <header>
        <div><h2>{source.document}</h2><p>{source.location}</p></div>
        <IconButton icon="close" label="Close" onClick={close} />
      </header>
      {error && <p className="error" role="alert">{error}</p>}
      {part && (
        <>
          <div className="passage">
            {part.blocks.map((b, i) => <p key={i}>{i >= source.start && i < source.end ? <mark>{b}</mark> : b}</p>)}
          </div>
          <a href={`/api/documents/${part.document_id}/download`}>Download the whole document</a>
        </>
      )}
    </aside>
  );
}
