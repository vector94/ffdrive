import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import {
  getJson, messageOf, sendJson, type MeReply, type NewUserBody, type PasswordBody, type Role, type UserReply,
} from "../api/client";
import { Failure } from "../components/Failure";
import { Field } from "../components/Field";
import { Message } from "../components/Notice";
import { Section } from "../components/Section";
import { day } from "../lib/format";
import { DANGER, INPUT, PRIMARY, SECONDARY } from "../lib/styles";
import { usePolling } from "../lib/usePolling";

const ROLE_NAMES: Record<Role, string> = { admin: "Admin", user: "User" };
const HINT = "At least 8 characters.";

/** Who can sign in: add an account, give one a new password, or remove one. Your own cannot be removed, so there is
 * always an admin. */
export function UsersView({ me }: { me: MeReply }) {
  const users = usePolling((signal) => getJson<UserReply[]>("/api/users", { signal }).then((r) => r.data), 0, false);
  const [changed, setChanged] = useState(0); // accounts changed in the list since: the add form's note is old news
  return (
    <div className="max-w-4xl">
      <h1 tabIndex={-1} className="text-[22px] font-semibold tracking-tight">Users</h1>
      <p className="mt-2 max-w-3xl text-sm text-muted">
        Everyone who can sign in. A user searches, asks and reads every file; an admin also adds and manages files,
        storage, clean-up and accounts.
      </p>
      <AddUser onAdded={users.reload} changed={changed} />
      <Accounts me={me} users={users.data} error={users.error} onChanged={() => {
        setChanged((n) => n + 1);
        users.reload();
      }} />
    </div>
  );
}

type Note = { text: string; problem: boolean } | null;

/** A new account: its name, a first password and its role, a user unless chosen otherwise. Its note goes once an
 * account in the list changes, so it never says "Added" next to a newer "Removed". */
function AddUser({ onAdded, changed }: { onAdded: () => void; changed: number }) {
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("user");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<Note>(null);
  const ids = { name: useId(), password: useId(), hint: useId(), role: useId() };
  useEffect(() => setNote(null), [changed]);

  async function add(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setNote(null);
    try {
      const body: NewUserBody = { name, password, role };
      const added = await sendJson<UserReply>("POST", "/api/users", body);
      setNote({ text: `Added ${added.name} as ${added.role === "admin" ? "an admin" : "a user"}.`, problem: false });
      setName("");
      setPassword("");
      setRole("user");
      onAdded();
    } catch (failure) {
      setNote({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section title="Add a user">
      <form onSubmit={add}
        className="grid gap-4 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1.3fr)_minmax(0,0.9fr)_auto] md:items-start">
        <Field id={ids.name} label="Name">
          <input id={ids.name} className={INPUT} value={name} onChange={(e) => setName(e.target.value)} required
            autoComplete="off" autoCapitalize="none" spellCheck={false} />
        </Field>
        <Field id={ids.password} label="Password">
          <input id={ids.password} type="password" className={INPUT} value={password} aria-describedby={ids.hint}
            onChange={(e) => setPassword(e.target.value)} required autoComplete="new-password" />
          <p id={ids.hint} className="text-xs text-muted">{HINT}</p>
        </Field>
        <Field id={ids.role} label="Role">
          <select id={ids.role} className={INPUT} value={role} onChange={(e) => setRole(e.target.value as Role)}>
            <option value="user">{ROLE_NAMES.user}</option>
            <option value="admin">{ROLE_NAMES.admin}</option>
          </select>
        </Field>
        <button type="submit" disabled={busy} className={`${PRIMARY} md:mt-[26px]`}>Add user</button>
      </form>
      {note && (
        <p role={note.problem ? "alert" : "status"} className={`mt-3 text-sm ${note.problem ? "text-bad" : ""}`}>
          {note.problem ? <Message text={note.text} /> : note.text}
        </p>
      )}
    </Section>
  );
}

type Open = { name: string; what: "remove" | "password" } | null; // the question or form open under an account

/** The accounts by name, each with its role and the day it was added, a new password and, but for your own, Remove,
 * asked about first. */
function Accounts({ me, users, error, onChanged }: {
  me: MeReply;
  users: UserReply[] | undefined;
  error: unknown;
  onChanged: () => void;
}) {
  const [open, setOpen] = useState<Open>(null);
  const [busy, setBusy] = useState(false);
  const [refused, setRefused] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const said = useRef<HTMLParagraphElement>(null);
  const buttons = useRef(new Map<string, HTMLButtonElement>()); // each row's buttons, to come back to

  function ask(name: string, what: "remove" | "password") {
    setOpen({ name, what });
    setRefused(null);
    setDone(null);
  }

  function close() {
    if (open) buttons.current.get(`${open.what} ${open.name}`)?.focus(); // back where the question started
    setOpen(null);
    setRefused(null);
  }

  async function change(call: () => Promise<void>, text: string) {
    setBusy(true);
    setRefused(null);
    try {
      await call();
      setOpen(null);
      setDone(text);
      setTimeout(() => said.current?.focus()); // the keyboard stays near the list, not at the top of the page
      onChanged();
    } catch (failure) {
      setRefused(messageOf(failure));
    } finally {
      setBusy(false);
    }
  }

  const address = (name: string) => `/api/users/${encodeURIComponent(name)}`;
  const remove = (name: string) =>
    change(() => sendJson<void>("DELETE", address(name)), `Removed ${name}.`);
  const setPassword = (name: string, password: string) => {
    const body: PasswordBody = { password };
    return change(() => sendJson<void>("PUT", `${address(name)}/password`, body),
      name === me.name ? "Your new password is saved." : `New password saved for ${name}, who signs in again with it.`);
  };
  const button = (key: string) => (element: HTMLButtonElement | null) => {
    if (element) buttons.current.set(key, element);
    else buttons.current.delete(key);
  };

  return (
    <Section title="Accounts">
      {error ? <Failure what="The accounts" error={error} className="mb-3" /> : null}
      <p ref={said} role="status" tabIndex={-1} className={done ? "mb-3 text-sm" : "sr-only"}>{done ?? ""}</p>
      {!users && !error && <p className="text-muted">Loading…</p>}
      {users && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[560px] text-left text-sm">
            <thead className="text-muted">
              <tr className="border-b border-line">
                <th scope="col" className="py-2 pr-4 font-medium">Name</th>
                <th scope="col" className="py-2 pr-4 font-medium">Role</th>
                <th scope="col" className="py-2 pr-4 font-medium">Added</th>
                <th scope="col" className="py-2 font-medium"><span className="sr-only">Actions</span></th>
              </tr>
            </thead>
            <tbody>
              {users.map((user) => {
                const mine = user.name === me.name;
                const here = open?.name === user.name ? open.what : null;
                return (
                  <AccountRow key={user.name} user={user} mine={mine} busy={busy} refused={refused} open={here}
                    onAsk={(what) => ask(user.name, what)} onClose={close} onRemove={() => void remove(user.name)}
                    onPassword={(password) => void setPassword(user.name, password)}
                    passwordButton={button(`password ${user.name}`)} removeButton={button(`remove ${user.name}`)} />
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

function AccountRow({ user, mine, busy, refused, open, onAsk, onClose, onRemove, onPassword, passwordButton,
  removeButton }: {
  user: UserReply;
  mine: boolean; // the account signed in: no Remove
  busy: boolean;
  refused: string | null;
  open: "remove" | "password" | null;
  onAsk: (what: "remove" | "password") => void;
  onClose: () => void;
  onRemove: () => void;
  onPassword: (password: string) => void;
  passwordButton: (element: HTMLButtonElement | null) => void;
  removeButton: (element: HTMLButtonElement | null) => void;
}) {
  return (
    <>
      <tr className="border-b border-line align-top">
        <th scope="row" className="py-3 pr-4 font-medium">
          {user.name}
          {mine && <> <span className="font-normal text-muted">(you)</span></>}
        </th>
        <td className="py-3 pr-4">{ROLE_NAMES[user.role]}</td>
        <td className="py-3 pr-4 whitespace-nowrap tabular-nums">{day(user.created_at)}</td>
        <td className="py-2.5 text-right whitespace-nowrap">
          <button type="button" ref={passwordButton} onClick={() => onAsk("password")}
            aria-label={`Set password for ${user.name}`} className={SECONDARY}>
            Set password
          </button>{" "}
          {!mine && (
            <button type="button" ref={removeButton} onClick={() => onAsk("remove")} aria-label={`Remove ${user.name}`}
              className={SECONDARY}>
              Remove
            </button>
          )}
        </td>
      </tr>
      {open && (
        <tr className="border-b border-line">
          <td colSpan={4} className="py-3">
            {open === "remove" ? (
              <div className="rounded-md border border-bad/40 bg-bad-soft px-4 py-3">
                <p>{`Remove ${user.name}? ${user.name} is signed out at once and can no longer sign in.`}</p>
                <div className="mt-2 flex gap-2">
                  <button type="button" onClick={onRemove} disabled={busy} className={DANGER}>Remove account</button>
                  <button type="button" onClick={onClose} className={SECONDARY} autoFocus>Keep</button>
                </div>
                {refused && <p role="alert" className="mt-2 text-bad"><Message text={refused} /></p>}
              </div>
            ) : (
              <NewPassword name={user.name} busy={busy} refused={refused} onSave={onPassword} onCancel={onClose} />
            )}
          </td>
        </tr>
      )}
    </>
  );
}

/** A new password for one account, under its row. */
function NewPassword({ name, busy, refused, onSave, onCancel }: {
  name: string;
  busy: boolean;
  refused: string | null;
  onSave: (password: string) => void;
  onCancel: () => void;
}) {
  const [password, setPassword] = useState("");
  const ids = { password: useId(), hint: useId() };
  return (
    <form className="rounded-md border border-line bg-paper px-4 py-3"
      onSubmit={(event) => {
        event.preventDefault();
        onSave(password);
      }}>
      <div className="flex flex-wrap items-end gap-3">
        <Field id={ids.password} label={`New password for ${name}`} className="min-w-0 flex-1 basis-64">
          <input id={ids.password} type="password" className={INPUT} value={password} aria-describedby={ids.hint}
            onChange={(e) => setPassword(e.target.value)} required autoComplete="new-password" autoFocus />
        </Field>
        <button type="submit" disabled={busy} className={PRIMARY}>Save password</button>
        <button type="button" onClick={onCancel} className={SECONDARY}>Cancel</button>
      </div>
      <p id={ids.hint} className="mt-1.5 text-xs text-muted">{HINT}</p>
      {refused && <p role="alert" className="mt-2 text-bad"><Message text={refused} /></p>}
    </form>
  );
}
