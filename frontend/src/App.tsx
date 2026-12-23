import { useCallback, useEffect, useRef, useState } from "react";
import { ask, get, post, remove, type Chat, type Event, type Source, type Turn } from "./api";
import { Auth } from "./Auth";
import { ChatView, SourcePanel } from "./ChatView";
import { Documents, Files } from "./Library";
import { Icon, IconButton, Logo, ThemeButton } from "./ui";

type Route = { view: "chat" | "documents" | "files"; id: number | null };

function parse(): Route {
  const [, view, id] = location.hash.split("/");
  if (view === "documents" || view === "files") return { view, id: null };
  return { view: "chat", id: Number(id) || null };
}

function apply(turn: Turn, e: Event): Turn {
  switch (e.type) {
    case "start": return { ...turn, id: e.turn_id };
    case "text": return { ...turn, answer: turn.answer + e.text };
    case "source": return { ...turn, sources: [...turn.sources, e.source] };
    case "step": {
      const known = turn.steps.some((s) => s.id === e.step.id);
      return { ...turn, steps: known ? turn.steps.map((s) => (s.id === e.step.id ? e.step : s)) : [...turn.steps, e.step] };
    }
    case "end": return {
      ...turn, status: e.status, error: e.error,
      steps: turn.steps.map((s) => (s.state === "running" ? { ...s, state: "failed" } : s)),
    };
  }
}

export function App() {
  const [email, setEmail] = useState<string | null | undefined>(undefined);
  useEffect(() => {
    const out = () => setEmail(null);
    addEventListener("signed-out", out);
    get<{ email: string }>("/me").then((m) => setEmail(m.email)).catch(out);
    return () => removeEventListener("signed-out", out);
  }, []);
  if (email === undefined) return null;
  if (email === null) return <Auth onSignedIn={setEmail} />;
  return <Workspace email={email} onSignOut={() => setEmail(null)} />;
}

function Workspace({ email, onSignOut }: { email: string; onSignOut: () => void }) {
  const [route, setRoute] = useState(parse);
  const [chats, setChats] = useState<Chat[]>([]);
  // Turns per chat, so an answer keeps arriving while you look at something else.
  // A chat the server hasn't named yet has a negative key.
  const [turns, setTurns] = useState<Record<number, Turn[]>>({});
  const [draft, setDraft] = useState(-1);
  const [source, setSource] = useState<Source | null>(null);
  const [menu, setMenu] = useState(false);
  const [find, setFind] = useState("");
  const [error, setError] = useState("");
  const stops = useRef<Record<number, AbortController>>({});
  const key = route.id ?? draft;

  const loadChats = useCallback(() => get<Chat[]>("/conversations").then(setChats).catch((e) => setError(e.message)), []);
  useEffect(() => { loadChats(); }, [loadChats]);
  useEffect(() => {
    const change = () => { setRoute(parse()); setSource(null); setMenu(false); setError(""); };
    addEventListener("hashchange", change);
    return () => removeEventListener("hashchange", change);
  }, []);
  useEffect(() => () => Object.values(stops.current).forEach((s) => s.abort()), []);

  const missing = route.view === "chat" && route.id !== null && !turns[route.id];
  useEffect(() => {
    if (!missing) return;
    const id = route.id!;
    get<{ turns: Turn[] }>(`/conversations/${id}`)
      .then((c) => setTurns((all) => (all[id] ? all : { ...all, [id]: c.turns })))
      .catch((e) => { setError(e.message); location.hash = "#/chat"; });
  }, [missing, route.id]);

  async function onAsk(text: string) {
    let at = key;
    const stop = new AbortController();
    stops.current[at] = stop;
    const blank: Turn = { question: text, answer: "", status: "running", error: null, steps: [], sources: [] };
    setTurns((all) => ({ ...all, [at]: [...(all[at] ?? []), blank] }));
    const update = (e: Event) => {
      const where = at;
      setTurns((all) => {
        const list = all[where];
        return list ? { ...all, [where]: [...list.slice(0, -1), apply(list.at(-1)!, e)] } : all;
      });
    };
    let ended = false;
    try {
      await ask(text, route.id, stop.signal, (e) => {
        if (e.type === "start" && at < 0) {
          const from = at;
          at = e.conversation_id;
          delete stops.current[from];
          stops.current[at] = stop;
          setTurns(({ [from]: list, ...rest }) => ({ ...rest, [e.conversation_id]: list }));
          // Only follow to the new chat if the person is still looking at it.
          const now = parse();
          if (now.view === "chat" && now.id === null) {
            history.replaceState(null, "", `#/chat/${at}`);
            setRoute(parse());
          }
          setDraft((d) => d - 1);
        }
        if (e.type === "start") loadChats();
        ended ||= e.type === "end";
        update(e);
      });
      if (!ended) update({ type: "end", status: "failed", error: "The connection was lost. Ask again to continue." });
    } catch (e) {
      const stopped = stop.signal.aborted;
      update({ type: "end", status: stopped ? "stopped" : "failed", error: stopped ? null : (e as Error).message });
    }
    if (stops.current[at] === stop) delete stops.current[at];
    loadChats();
  }

  async function deleteChat(chat: Chat) {
    if (!confirm(`Delete "${chat.title}"? This can't be undone.`)) return;
    stops.current[chat.id]?.abort();
    try {
      await remove(`/conversations/${chat.id}`);
      if (route.id === chat.id) location.hash = "#/chat";
      loadChats();
    } catch (e) { setError((e as Error).message); }
  }

  const shown = chats.filter((c) => c.title.toLowerCase().includes(find.trim().toLowerCase()));
  const close = useCallback(() => setSource(null), []);
  const here = (view: Route["view"], id: number | null = null) =>
    route.view === view && route.id === id ? { "aria-current": "page" as const } : {};

  return (
    <div className={source ? "app reading" : "app"}>
      <header className="topbar">
        <IconButton icon={menu ? "close" : "menu"} label={menu ? "Close menu" : "Open menu"} onClick={() => setMenu(!menu)} />
        <span className="brand"><Logo size={24} />FlameRTS</span>
      </header>
      <nav className={menu ? "side open" : "side"} aria-label="Main">
        <p className="brand"><Logo />FlameRTS</p>
        <a className="new" href="#/chat" {...here("chat")}
          onClick={() => { setMenu(false); setTurns(({ [draft]: _, ...rest }) => (stops.current[draft] ? { ...rest, [draft]: _ } : rest)); }}>
          <Icon name="plus" />New chat
        </a>
        <a href="#/documents" {...here("documents")}><Icon name="doc" />Documents</a>
        <a href="#/files" {...here("files")}><Icon name="download" />Created files</a>
        {chats.length > 0 && (
          <label className="find"><Icon name="search" size={16} />
            <input type="search" value={find} onChange={(e) => setFind(e.target.value)} placeholder="Search chats" aria-label="Search chats" />
          </label>
        )}
        <ul>
          {shown.map((c) => (
            <li key={c.id}>
              <a href={`#/chat/${c.id}`} title={c.title} {...here("chat", c.id)}>{c.title}</a>
              <IconButton icon="trash" label={`Delete chat ${c.title}`} onClick={() => deleteChat(c)} />
            </li>
          ))}
          {chats.length > 0 && shown.length === 0 && <li className="none">No chats match.</li>}
        </ul>
        <footer>
          <i className="avatar" aria-hidden="true">{email[0].toUpperCase()}</i>
          <span title={email}>{email}</span>
          <ThemeButton />
          <IconButton icon="out" label="Sign out" onClick={() => post("/auth/logout").then(onSignOut).catch((e) => setError(e.message))} />
        </footer>
      </nav>
      <main>
        {error && <p className="error banner" role="alert">{error}</p>}
        {route.view === "documents" && <Documents />}
        {route.view === "files" && <Files />}
        {route.view === "chat" && (
          <ChatView key={key} turns={turns[key] ?? []} loading={missing} onAsk={onAsk}
            onStop={() => stops.current[key]?.abort()} open={setSource} />
        )}
      </main>
      {source && <SourcePanel source={source} close={close} />}
    </div>
  );
}
