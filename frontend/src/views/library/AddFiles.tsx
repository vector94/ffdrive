import { useEffect, useId, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import {
  getJson, messageOf, sendForm, sendJson,
  type AddReply, type FolderNodeReply, type PathInspectReply, type PlaceTreeReply, type UploadReply,
} from "../../api/client";
import { Field } from "../../components/Field";
import { Message } from "../../components/Notice";
import { PathPicker } from "../../components/PathPicker";
import { Section } from "../../components/Section";
import { announceChange, useChanges } from "../../lib/changes";
import { count } from "../../lib/format";
import { PRIMARY, SECONDARY } from "../../lib/styles";
import { usePolling } from "../../lib/usePolling";

const INPUT = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] placeholder:text-muted";
// What can be chosen to upload: recordings and sound, and the files read page by page, as the server's kinds.py says
const ACCEPTED = ["video/*", "audio/*", ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp",
  ".txt", ".md", ".html", ".htm", ".xhtml", ".svg", ".epub", ".xps", ".fb2", ".mobi", ".cbz", ".docx", ".pptx",
  ".xlsx", ".odt", ".odp"].join(",");

type Note = { text: string; problem: boolean } | null;

/** Adds files to process, by their path on this computer or by upload. Recordings, PDFs, PowerPoint decks, documents
 * and pictures are processed. */
export function AddFiles({ onQueued }: { onQueued: () => void }) {
  const trees = usePolling((signal) => getJson<PlaceTreeReply[]>("/api/tree", { signal }).then((r) => r.data), 15_000);
  useChanges(trees.reload);
  const places = trees.data ?? [];

  const [path, setPath] = useState("");
  const [browsing, setBrowsing] = useState(false);
  const [inspected, setInspected] = useState<PathInspectReply | null>(null);
  const [busy, setBusy] = useState(false);
  const [pathNote, setPathNote] = useState<Note>(null);
  const [uploadNote, setUploadNote] = useState<Note>(null);
  const [withSound, setWithSound] = useState(false); // recordings: also keep the speech as sound (level B)

  const [place, setPlace] = useState("");
  const [folderInPlace, setFolderInPlace] = useState("");
  const [subfolder, setSubfolder] = useState("");
  const [chosenFiles, setChosenFiles] = useState<File[]>([]);
  const [important, setImportant] = useState<Set<number>>(new Set());

  const chooser = useRef<HTMLInputElement>(null);
  const folderChooser = useRef<HTMLInputElement>(null);
  const ids = {
    path: useId(), files: useId(), folderUpload: useId(), place: useId(), folder: useId(), subfolder: useId(),
  };

  useEffect(() => {
    const trimmed = path.trim();
    if (!trimmed) {
      setInspected(null);
      return;
    }
    const stop = new AbortController();
    getJson<PathInspectReply>(`/api/fs/inspect?path=${encodeURIComponent(trimmed)}`, { signal: stop.signal })
      .then((reply) => setInspected(reply.data))
      .catch(() => {
        if (!stop.signal.aborted) setInspected(null);
      });
    return () => stop.abort();
  }, [path]);

  const activePlace = places.find((item) => item.name === place) ?? null;
  const folders = activePlace ? folderChoices(activePlace.tree) : [];

  async function queue(send: () => Promise<AddReply | UploadReply>, tell: (note: Note) => void, after: () => void) {
    setBusy(true);
    setPathNote(null);
    setUploadNote(null);
    try {
      const reply = await send();
      tell({ text: queuedText(reply), problem: false });
      after();
      if ("place" in reply && reply.place) announceChange();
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
      setPathNote, () => setPath(""));
  }

  function pickFiles(event: ChangeEvent<HTMLInputElement>) {
    const next = Array.from(event.currentTarget.files ?? []);
    setChosenFiles(next);
    setImportant(new Set());
    setUploadNote(null);
  }

  function toggleImportant(index: number) {
    setImportant((now) => {
      const next = new Set(now);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  }

  function upload(event: FormEvent) {
    event.preventDefault();
    if (!chosenFiles.length) {
      setUploadNote({ text: "Choose files to upload first.", problem: true });
      return;
    }
    const form = new FormData();
    chosenFiles.forEach((file, index) => {
      form.append("files", file);
      form.append("modified", String(file.lastModified)); // the file's own date, not the upload's
      if (place) {
        form.append("paths", relativeName(file));
        if (important.has(index)) form.append("important", String(index));
      }
    });
    form.append("level", withSound ? "B" : "A");
    if (place) {
      form.append("place", place);
      const targetFolder = [folderInPlace, subfolder.trim().replace(/^\/+|\/+$/g, "")].filter(Boolean).join("/");
      if (targetFolder) form.append("folder", targetFolder);
    }
    void queue(() => sendForm<UploadReply>("/api/upload", form), setUploadNote, () => {
      setChosenFiles([]);
      setImportant(new Set());
      if (chooser.current) chooser.current.value = "";
      if (folderChooser.current) folderChooser.current.value = "";
    });
  }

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
                <input id={ids.path} className={INPUT} value={path} onChange={(e) => setPath(e.target.value)} required
                  placeholder="/Users/me/Recordings" autoComplete="off" spellCheck={false} />
                <button type="button" onClick={() => setBrowsing(true)} aria-label="Browse for file or folder"
                  className={SECONDARY}>
                  Browse…
                </button>
              </div>
            </Field>
            <button type="submit" disabled={busy} className={PRIMARY}>Add</button>
          </div>
          {inspected?.exists && inspected.kind && (
            <p className="mt-1.5 text-xs text-muted">
              {inspected.kind === "folder"
                ? "Detected: folder"
                : inspected.processable
                  ? "Detected: file"
                  : "Detected: file (this file type is not processed yet)"}
            </p>
          )}
          <Said note={pathNote} />
        </form>

        <form onSubmit={upload} className="grid gap-3">
          <div className="flex items-end gap-3">
            <Field id={ids.files} label="Or upload files" className="min-w-0 flex-1">
              <input id={ids.files} ref={chooser} type="file" multiple accept={ACCEPTED}
                onChange={pickFiles}
                className={`${INPUT} py-1.5 file:mr-3 file:rounded file:border-0 file:bg-cobalt-soft file:px-3 file:py-1 file:text-sm file:font-medium file:text-cobalt`} />
            </Field>
            <input id={ids.folderUpload} ref={folderChooser} type="file" multiple
              {...({ webkitdirectory: "" } as Record<string, string>)}
              onChange={pickFiles} className="sr-only" aria-label="Upload a folder" />
            <button type="button" onClick={() => folderChooser.current?.click()} className={SECONDARY}>
              Choose folder…
            </button>
            <button type="submit" disabled={busy} className={PRIMARY}>Upload</button>
          </div>

          {places.length > 0 && (
            <div className="grid gap-3 rounded-md border border-line bg-surface p-3">
              <Field id={ids.place} label="Save uploaded files in">
                <select id={ids.place} className={INPUT} value={place} onChange={(event) => {
                  setPlace(event.target.value);
                  setFolderInPlace("");
                }}>
                  <option value="">Quick upload (Added in the app)</option>
                  {places.map((item) => (
                    <option key={item.name} value={item.name}>{`${item.name} (${item.root})`}</option>
                  ))}
                </select>
              </Field>
              {activePlace && (
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field id={ids.folder} label="Folder in place">
                    <select id={ids.folder} className={INPUT} value={folderInPlace}
                      onChange={(event) => setFolderInPlace(event.target.value)}>
                      <option value="">{`${activePlace.name} (top folder)`}</option>
                      {folders.map((folder) => (
                        <option key={folder} value={folder}>{folder}</option>
                      ))}
                    </select>
                  </Field>
                  <Field id={ids.subfolder} label="New subfolder (optional)">
                    <input id={ids.subfolder} className={INPUT} value={subfolder}
                      onChange={(event) => setSubfolder(event.target.value)}
                      placeholder="2026/Nov" autoComplete="off" spellCheck={false} />
                  </Field>
                </div>
              )}
              {activePlace && chosenFiles.length > 0 && (
                <fieldset className="rounded border border-line bg-paper px-3 pt-1 pb-2.5">
                  <legend className="px-1 text-xs font-medium text-muted">Which of them are important?</legend>
                  <ul className="mt-1 grid max-h-36 gap-1.5 overflow-y-auto text-sm">
                    {chosenFiles.map((file, index) => {
                      const label = relativeName(file);
                      return (
                        <li key={`${label}-${index}`}>
                          <label className="flex items-center gap-2">
                            <input type="checkbox" checked={important.has(index)}
                              onChange={() => toggleImportant(index)} className="accent-cobalt" />
                            <span className="truncate">{label}</span>
                          </label>
                        </li>
                      );
                    })}
                  </ul>
                </fieldset>
              )}
            </div>
          )}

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
      <PathPicker open={browsing} title="Choose a file or folder" initialPath={path} allowFiles={true}
        onClose={() => setBrowsing(false)}
        onChoose={(chosen) => {
          setPath(chosen);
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

function relativeName(file: File): string {
  const rel = (file as File & { webkitRelativePath?: string }).webkitRelativePath;
  return rel && rel.trim() ? rel : file.name;
}

function folderChoices(node: FolderNodeReply): string[] {
  const found: string[] = [];
  for (const child of node.folders) {
    found.push(child.path);
    found.push(...folderChoices(child));
  }
  return found;
}

function queuedText(reply: AddReply | UploadReply): string {
  const queued = reply.queued.length;
  const parts: string[] = [];
  if ("place" in reply && reply.place) {
    const saved = reply.saved?.length ?? 0;
    parts.push(`${count(saved)} ${saved === 1 ? "file" : "files"} saved in ${reply.place}; ${count(queued)} queued.`);
  } else {
    parts.push(`${count(queued)} ${queued === 1 ? "file" : "files"} queued.`);
  }
  if ("skipped" in reply && reply.skipped.length) {
    parts.push(`Not processed yet (other file types): ${reply.skipped.join(", ")}.`);
  }
  if ("skipped_by_rule" in reply && reply.skipped_by_rule && reply.skipped_by_rule.length) {
    parts.push(`Skipped by rule: ${reply.skipped_by_rule.map((item) => item.path.split(/[\\/]/).pop()).join(", ")}.`);
  }
  return parts.join(" ");
}
