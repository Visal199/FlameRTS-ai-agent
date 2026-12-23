import { useCallback, useEffect, useRef, useState } from "react";
import { day, fileSize, get, patch, post, remove, type Doc, type MadeFile } from "./api";

export const TYPES = ".pdf,.docx,.xlsx,.csv,.txt,.md";

export function Documents() {
  const [docs, setDocs] = useState<Doc[] | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [uploading, setUploading] = useState(0);
  const [over, setOver] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  const load = useCallback(() => get<Doc[]>("/documents").then(setDocs).catch((e) => setErrors([e.message])), []);
  useEffect(() => { load(); }, [load]);
  const processing = docs?.some((d) => d.status === "processing");
  useEffect(() => {
    if (!processing) return;
    const timer = setInterval(load, 1500);
    return () => clearInterval(timer);
  }, [processing, load]);

  async function upload(list: FileList | null) {
    const files = [...(list ?? [])];
    setErrors([]);
    setUploading((n) => n + files.length);
    for (const file of files) {
      const body = new FormData();
      body.append("file", file);
      try { await post("/documents", body); }
      catch (e) { setErrors((all) => [...all, `${file.name}: ${(e as Error).message}`]); }
      setUploading((n) => n - 1);
      load();
    }
  }

  const act = (work: Promise<unknown>) => work.then(load).catch((e) => setErrors([e.message]));

  return (
    <section className="page">
      <h1>Documents</h1>
      <div
        className={over ? "drop over" : "drop"}
        onDragOver={(e) => { e.preventDefault(); setOver(true); }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); upload(e.dataTransfer.files); }}
      >
        <button className="primary" onClick={() => input.current!.click()}>Upload files</button>
        <p>or drop them here. PDF, Word, Excel, CSV, text or Markdown.</p>
        <input ref={input} type="file" multiple accept={TYPES} hidden
          onChange={(e) => { upload(e.target.files); e.target.value = ""; }} />
      </div>
      {uploading > 0 && <p role="status">Uploading {uploading} {uploading === 1 ? "file" : "files"}…</p>}
      {errors.map((e) => <p className="error" role="alert" key={e}>{e}</p>)}
      {docs?.length === 0 && !uploading && <p className="hint">Nothing here yet. Upload a file, then ask about it in a new chat.</p>}
      <ul className="ledger">
        {docs?.map((d) => (
          <li key={d.id}>
            <div className="entry">
              <a href={`/api/documents/${d.id}/download`}>{d.name}</a>
              <span>
                {d.status === "processing" ? "Reading the text…" : `${fileSize(d.size)}, added ${day(d.created_at)}`}
                {!d.mine && ", shared with you"}
              </span>
              {d.error && <span className="error">{d.error}</span>}
            </div>
            {d.mine && (
              <>
                <label className="toggle">
                  <input type="checkbox" checked={d.shared}
                    onChange={() => act(patch(`/documents/${d.id}`, { shared: !d.shared }))} />
                  Share with everyone here
                </label>
                <button className="link" aria-label={`Delete ${d.name}`}
                  onClick={() => confirm(`Delete "${d.name}"? This can't be undone.`) && act(remove(`/documents/${d.id}`))}>
                  Delete
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}

export function Files() {
  const [files, setFiles] = useState<MadeFile[] | null>(null);
  const [error, setError] = useState("");
  const load = () => get<MadeFile[]>("/files").then(setFiles).catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);
  return (
    <section className="page">
      <h1>Created files</h1>
      {error && <p className="error" role="alert">{error}</p>}
      {files?.length === 0 && <p className="hint">Ask for a report, spreadsheet, web page or letter in a chat, and it is kept here.</p>}
      <ul className="ledger">
        {files?.map((f) => (
          <li key={f.id}>
            <div className="entry">
              <a href={`/api/files/${f.id}/download`}>{f.name}</a>
              <span>{fileSize(f.size)}, made {day(f.created_at)}</span>
            </div>
            <button className="link" aria-label={`Delete ${f.name}`}
              onClick={() => confirm(`Delete "${f.name}"? This can't be undone.`)
                && remove(`/files/${f.id}`).then(load).catch((e) => setError(e.message))}>
              Delete
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
