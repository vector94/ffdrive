import { useId, useRef, useState, type FormEvent } from "react";
import { messageOf, sendForm, sendJson, type AddReply, type UploadReply } from "../../api/client";
import { Field } from "../../components/Field";
import { Message } from "../../components/Notice";
import { Section } from "../../components/Section";
import { count } from "../../lib/format";
import { PRIMARY } from "../../lib/styles";

const INPUT = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] placeholder:text-muted/70";

/** Adds files to process, by their path on this computer or by upload. Recordings and PDFs are processed. */
export function AddFiles({ onQueued }: { onQueued: () => void }) {
  const [path, setPath] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ text: string; problem: boolean } | null>(null);
  const chooser = useRef<HTMLInputElement>(null);
  const ids = { path: useId(), files: useId() };

  async function queue(send: () => Promise<AddReply | UploadReply>, after: () => void) {
    setBusy(true);
    setNote(null);
    try {
      setNote({ text: queuedText(await send()), problem: false });
      after();
      onQueued();
    } catch (failure) {
      setNote({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  function add(event: FormEvent) {
    event.preventDefault();
    void queue(() => sendJson<AddReply>("POST", "/api/add", { path: path.trim() }), () => setPath(""));
  }

  function upload(event: FormEvent) {
    event.preventDefault();
    const chosen = chooser.current?.files;
    if (!chosen?.length) {
      setNote({ text: "Choose one or more files first.", problem: true });
      return;
    }
    const form = new FormData();
    for (const file of Array.from(chosen)) form.append("files", file);
    void queue(() => sendForm<UploadReply>("/api/upload", form), () => {
      if (chooser.current) chooser.current.value = "";
    });
  }

  return (
    <Section title="Add files">
      <p className="mb-4 max-w-3xl text-sm text-muted">
        Files stay where they are. Slimstore reads them and keeps what it makes in its own folder. PDFs go first, so
        recordings can find their pages.
      </p>
      <div className="grid gap-x-8 gap-y-4 lg:grid-cols-2">
        <form onSubmit={add} className="flex items-end gap-3">
          <Field id={ids.path} label="File or folder on this computer" className="min-w-0 flex-1">
            <input id={ids.path} className={INPUT} value={path} onChange={(e) => setPath(e.target.value)} required
              placeholder="/Users/me/Recordings" autoComplete="off" spellCheck={false} />
          </Field>
          <button type="submit" disabled={busy} className={PRIMARY}>Add</button>
        </form>
        <form onSubmit={upload} className="flex items-end gap-3">
          <Field id={ids.files} label="Or upload files" className="min-w-0 flex-1">
            <input id={ids.files} ref={chooser} type="file" multiple accept="video/*,audio/*,.pdf"
              className={`${INPUT} py-1.5 file:mr-3 file:rounded file:border-0 file:bg-cobalt-soft file:px-3 file:py-1 file:text-sm file:font-medium file:text-cobalt`} />
          </Field>
          <button type="submit" disabled={busy} className={PRIMARY}>Upload</button>
        </form>
      </div>
      {note && (
        <p role={note.problem ? "alert" : "status"} className={`mt-3 text-sm ${note.problem ? "text-bad" : ""}`}>
          {note.problem ? <Message text={note.text} /> : note.text}
        </p>
      )}
    </Section>
  );
}

function queuedText(reply: AddReply | UploadReply): string {
  const queued = reply.queued.length;
  const parts = [`${count(queued)} ${queued === 1 ? "file" : "files"} queued.`];
  if ("skipped" in reply && reply.skipped.length) {
    parts.push(`Not processed yet (other file types): ${reply.skipped.join(", ")}.`);
  }
  return parts.join(" ");
}
