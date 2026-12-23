import { useEffect, useState, type FormEvent } from "react";
import { get, post } from "./api";
import { Icon, Logo, ThemeButton } from "./ui";

export function Auth({ onSignedIn }: { onSignedIn: (email: string) => void }) {
  const [options, setOptions] = useState({ first_account: false, signup_open: false, needs_code: false });
  const [joining, setJoining] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [show, setShow] = useState(false);

  useEffect(() => {
    get<typeof options>("/auth/options")
      .then((o) => { setOptions(o); setJoining(o.first_account); })
      .catch((e) => setError(e.message));
  }, []);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const body = Object.fromEntries(new FormData(e.currentTarget));
    setBusy(true);
    setError("");
    try {
      onSignedIn((await post<{ email: string }>(joining ? "/auth/signup" : "/auth/login", body)).email);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  const code = joining && options.needs_code;
  return (
    <main className="auth">
      <div className="auth-theme"><ThemeButton /></div>
      <form className="auth-form" onSubmit={submit}>
        <header>
          <Logo size={52} />
          <h1>{joining ? "Create your account" : "Welcome back"}</h1>
          <p className="hint">{joining ? "Start chatting with FlameRTS and your documents." : "Sign in to continue to FlameRTS."}</p>
        </header>
        <label>Email<input name="email" type="email" autoComplete="email" placeholder="you@example.com" required autoFocus /></label>
        <div className="field">
          <label htmlFor="password">Password</label>
          <div className="secret">
            <input id="password" name="password" type={show ? "text" : "password"} required minLength={8}
              autoComplete={joining ? "new-password" : "current-password"} aria-describedby={joining ? "rule" : undefined} />
            <button type="button" className="icon" aria-pressed={show} aria-label="Show password" title={show ? "Hide password" : "Show password"}
              onClick={() => setShow(!show)}><Icon name="eye" /></button>
          </div>
          {joining && <small id="rule">At least 8 characters</small>}
        </div>
        {code && <label>Sign-up code<input name="code" required /><small>Ask the person who runs this server</small></label>}
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary" disabled={busy}>{busy ? "One moment…" : joining ? "Create account" : "Sign in"}</button>
        {options.signup_open && !options.first_account && (
          <p className="switch">
            {joining ? "Already have an account?" : "New here?"}{" "}
            <button type="button" className="link" onClick={() => { setJoining(!joining); setError(""); }}>
              {joining ? "Sign in" : "Create an account"}
            </button>
          </p>
        )}
      </form>
    </main>
  );
}
