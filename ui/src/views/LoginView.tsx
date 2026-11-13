import { useId, useState, type FormEvent } from "react";
import { ApiError, messageOf, sendJson, type LoginBody, type MeReply } from "../api/client";
import { Field } from "../components/Field";
import { Message } from "../components/Notice";
import { INPUT, PRIMARY } from "../lib/styles";

/** Signing in with a name and a password. A wrong password and a name no one has get the same answer. */
export function LoginView({ onSignedIn }: { onSignedIn: (me: MeReply) => void }) {
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const ids = { name: useId(), password: useId() };

  async function signIn(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setRefused(null);
    try {
      const body: LoginBody = { name, password };
      onSignedIn(await sendJson<MeReply>("POST", "/api/login", body));
    } catch (failure) {
      setRefused(failure instanceof ApiError && failure.status === 401 ? "Wrong name or password." : messageOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto max-w-sm md:mt-10">
      <h1 tabIndex={-1} className="text-[22px] font-semibold tracking-tight">Sign in</h1>
      <form onSubmit={signIn} className="mt-5 grid gap-4 rounded-md border border-line bg-surface p-5">
        <Field id={ids.name} label="Name">
          <input id={ids.name} className={INPUT} value={name} onChange={(e) => setName(e.target.value)} required
            autoComplete="username" autoCapitalize="none" spellCheck={false} />
        </Field>
        <Field id={ids.password} label="Password">
          <input id={ids.password} type="password" className={INPUT} value={password}
            onChange={(e) => setPassword(e.target.value)} required autoComplete="current-password" />
        </Field>
        {refused && (
          <p role="alert" className="text-sm text-bad">
            <Message text={refused} />
          </p>
        )}
        <button type="submit" disabled={busy} className={PRIMARY}>Sign in</button>
      </form>
      <p className="mt-4 text-sm leading-6 text-muted">
        No account yet? An admin adds accounts on the Users page. The first admin is made on the command line, with{" "}
        <code className="rounded border border-line bg-surface px-1.5 py-0.5 font-mono text-[13px] text-ink select-all">
          uv run ffdrive add-user NAME --admin
        </code>
        .
      </p>
    </div>
  );
}
