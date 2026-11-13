import { useId, useRef, useState, type FormEvent } from "react";
import {
  getJson, messageOf, sendForm, sendJson,
  type AddReply, type PathInspectReply, type UploadReply,
} from "../../api/client";
import { Field } from "../../components/Field";
import { Message } from "../../components/Notice";
import { PathPicker } from "../../components/PathPicker";
import { Section } from "../../components/Section";
import { count } from "../../lib/format";
import { INPUT, PRIMARY, SECONDARY } from "../../lib/styles";

// What can be chosen to upload: recordings and sound, and the files read page by page, as the server's kinds.py says
const ACCEPTED = ["video/*", "audio/*", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp",
  ".txt", ".md", ".html", ".htm", ".xhtml", ".svg", ".epub", ".xps", ".fb2", ".mobi", ".cbz", ".docx", ".pptx",
  ".xlsx", ".odt", ".odp"].join(",");

type Note = { text: string; problem: boolean } | null;

/** Adds files to process, by their path on this computer or by upload. Recordings, PDFs, PowerPoint decks, documents
 * and pictures are processed. */
export function AddFiles({ onQueued }: { onQueued: () => void }) {
  const [path, setPath] = useState("");
  const [browsing, setBrowsing] = useState(false);
  const [inspected, setInspected] = useState<PathInspectReply | null>(null);
  const [busy, setBusy] = useState(false);
  const [pathNote, setPathNote] = useState<Note>(null);
  const [uploadNote, setUploadNote] = useState<Note>(null);
  const [withSound, setWithSound] = useState(false); // recordings: also keep the speech as sound (level B)
  const chooser = useRef<HTMLInputElement>(null);
  const ids = { path: useId(), files: useId() };

  async function inspectTypedPath(raw: string) {
    const trimmed = raw.trim();
    if (!trimmed) {
      setInspected(null);
      return;
    }
    try {
      const reply = await getJson<PathInspectReply>(`/api/fs/inspect?path=${encodeURIComponent(trimmed)}`);
      setInspected(reply.data);
    } catch {
      setInspected(null);
    }
  }

  async function queue(send: () => Promise<AddReply | UploadReply>, tell: (note: Note) => void, after: () => void) {
    setBusy(true);
    setPathNote(null);
    setUploadNote(null);
    try {
      tell({ text: queuedText(await send()), problem: false });
      after();
      onQueued();
    } catch (failure) {
      tell({ text: messageOf(failure), problem: true });
    } finally {
      setBusy(false);
    }
  }

  function add(event: FormEvent) {
    event.preventDefault();
    void queue(() => sendJson<AddReply>("POST", "/api/add", { path: path.trim(), level: withSound ? "B" : "A" }),
      setPathNote, () => {
        setPath("");
        setInspected(null);
      });
  }

  function upload(event: FormEvent) {
    event.preventDefault();
    const chosen = chooser.current?.files;
    if (!chosen?.length) {
      setUploadNote({ text: "Choose files to upload first.", problem: true });
      return;
    }
    const form = new FormData();
    for (const file of Array.from(chosen)) {
      form.append("files", file);
      form.append("modified", String(file.lastModified)); // the file's own date, not the upload's
    }
    form.append("level", withSound ? "B" : "A");
    void queue(() => sendForm<UploadReply>("/api/upload", form), setUploadNote, () => {
      if (chooser.current) chooser.current.value = "";
    });
  }

  const hint = inspected
    ? (!inspected.exists
      ? "No such file or folder."
      : (!inspected.processable ? "ffdrive cannot read this kind of file." : null))
    : null;

  return (
    <Section title="Add files">
      <p className="mb-4 max-w-3xl text-sm text-muted">
        Files stay where they are. ffdrive reads them and keeps what it makes in its own folder. PDFs, decks, documents
        and pictures go first, so recordings can find their pages and slides.
      </p>
      <div className="grid gap-x-8 gap-y-5 lg:grid-cols-2">
        <form onSubmit={add}>
          <div className="flex items-end gap-3">
            <Field id={ids.path} label="File or folder on this computer" className="min-w-0 flex-1">
              <div className="flex gap-2">
                <input id={ids.path} className={INPUT} value={path}
                  onChange={(e) => {
                    setPath(e.target.value);
                    setInspected(null);
                  }}
                  onBlur={() => void inspectTypedPath(path)}
                  required placeholder="/Users/me/Recordings" autoComplete="off" spellCheck={false} />
                <button type="button" onClick={() => setBrowsing(true)} aria-label="Browse for a file or folder to add"
                  className={SECONDARY}>
                  Browse…
                </button>
              </div>
            </Field>
            <button type="submit" disabled={busy} className={PRIMARY}>Add</button>
          </div>
          {hint && <p className="mt-2 text-sm text-bad">{hint}</p>}
          <Said note={pathNote} />
        </form>
        <form onSubmit={upload}>
          <div className="flex items-end gap-3">
            <Field id={ids.files} label="Or upload files" className="min-w-0 flex-1">
              <input id={ids.files} ref={chooser} type="file" multiple accept={ACCEPTED}
                onChange={() => setUploadNote(null)}
                className={`${INPUT} py-1.5 file:mr-3 file:rounded file:border-0 file:bg-cobalt-soft file:px-3 file:py-1 file:text-sm file:font-medium file:text-cobalt`} />
            </Field>
            <button type="submit" disabled={busy} className={PRIMARY}>Upload</button>
          </div>
          <Said note={uploadNote} />
        </form>
      </div>
      <label className="mt-4 flex max-w-3xl items-start gap-2 text-sm">
        <input type="checkbox" checked={withSound} onChange={(event) => setWithSound(event.target.checked)}
          className="mt-1 accent-cobalt" />
        <span>
          Also keep the speech as sound, to play a recording alongside its slides. It adds about 9 MB for each hour
          of recording.
        </span>
      </label>
      <PathPicker open={browsing} title="Choose a file or folder to add" initialPath={path} allowFiles={true}
        onClose={() => setBrowsing(false)}
        onChoose={(chosen) => {
          setPath(chosen);
          setInspected(null);
          setBrowsing(false);
        }} />
    </Section>
  );
}

/** What adding files did, under the form that did it. */
function Said({ note }: { note: Note }) {
  if (!note) return null;
  return (
    <p role={note.problem ? "alert" : "status"} className={`mt-2 text-sm ${note.problem ? "text-bad" : ""}`}>
      {note.problem ? <Message text={note.text} /> : note.text}
    </p>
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
