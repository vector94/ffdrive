import { FileLock, FileX, FolderLock, LoaderCircle, type LucideIcon } from "lucide-react";
import { useId, useState, type FormEvent } from "react";
import { messageOf, sendJson, type FlaggedFile, type PlaceKind, type ScanReply } from "../../api/client";
import { Field } from "../../components/Field";
import { Message } from "../../components/Notice";
import { Path } from "../../components/Path";
import { PathPicker } from "../../components/PathPicker";
import { Section } from "../../components/Section";
import { count, size, within } from "../../lib/format";
import { PRIMARY, SECONDARY } from "../../lib/styles";

const KINDS: { value: PlaceKind | ""; label: string }[] = [
  { value: "", label: "Same as before, or Folder" },
  { value: "shared_site", label: "Shared site" },
  { value: "personal_drive", label: "Personal drive" },
  { value: "recording_platform", label: "Recording platform" },
  { value: "folder", label: "Folder" },
];

const INPUT = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] placeholder:text-muted";

/** Scans a folder as a place. The server reads and counts what it holds, and changes nothing in it. */
export function ScanForm({ onScanned }: { onScanned: (reply: ScanReply) => void }) {
  const [path, setPath] = useState("");
  const [name, setName] = useState("");
  const [kind, setKind] = useState<PlaceKind | "">("");
  const [busy, setBusy] = useState(false);
  const [browsing, setBrowsing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ids = { path: useId(), name: useId(), kind: useId() };

  async function scan(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onScanned(await sendJson<ScanReply>("POST", "/api/scan", { path, name, ...(kind ? { kind } : {}) }));
    } catch (failure) {
      setError(messageOf(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Section title="Scan a place">
      <form
        onSubmit={scan}
        className="grid gap-4 md:grid-cols-[minmax(0,2fr)_minmax(0,1.2fr)_minmax(0,1.3fr)_auto] md:items-end"
      >
        <Field id={ids.path} label="Folder to scan">
          <div className="flex gap-2">
            <input id={ids.path} className={INPUT} value={path} onChange={(e) => setPath(e.target.value)} required
              placeholder="/Volumes/Team/Projects" autoComplete="off" spellCheck={false} />
            <button type="button" onClick={() => setBrowsing(true)} aria-label="Browse for folder to scan"
              className={SECONDARY}>
              Browse…
            </button>
          </div>
        </Field>
        <Field id={ids.name} label="Name of the place">
          <input id={ids.name} className={INPUT} value={name} onChange={(e) => setName(e.target.value)} required
            placeholder="Team site" autoComplete="off" />
        </Field>
        <Field id={ids.kind} label="Kind">
          <select id={ids.kind} className={INPUT} value={kind} onChange={(e) => setKind(e.target.value as PlaceKind | "")}>
            {KINDS.map(({ value, label }) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
        </Field>
        <button
          type="submit"
          disabled={busy}
          className={PRIMARY}
        >
          {busy && <LoaderCircle aria-hidden="true" className="size-4 animate-spin motion-reduce:animate-none" />}
          {busy ? "Scanning…" : "Scan"}
        </button>
        {error && (
          <p role="alert" className="text-bad md:col-span-4">
            <Message text={error} />
          </p>
        )}
      </form>
      <PathPicker open={browsing} title="Choose a folder to scan" initialPath={path} allowFiles={false}
        onClose={() => setBrowsing(false)}
        onChoose={(chosen) => {
          setPath(chosen);
          setBrowsing(false);
        }} />
    </Section>
  );
}

const SHOWN = 20; // the first items of a long list; "Show all" shows the rest

/** The last scan in one line, then the files and folders it could not use, each with why. */
export function LastScan({ reply, flagged }: { reply: ScanReply; flagged: FlaggedFile[] }) {
  const files = (n: number) => `${count(n)} ${n === 1 ? "file" : "files"}`;
  const empty = flagged.filter((file) => file.state === "empty");
  const unreadable = flagged.filter((file) => file.state === "unreadable");
  return (
    <Section title="Last scan">
      <p className="tabular-nums">
        {`${reply.place_name}: ${files(reply.files)}, ${size(reply.total_bytes)} ` +
          `(new ${count(reply.new)}, changed ${count(reply.changed)}, removed ${count(reply.removed)})`}
      </p>
      <div className="mt-4 grid gap-3">
        <Callout Icon={FileX} title="Empty files" total={reply.empty} root={reply.root}
          items={empty.map((file) => [file.path, file.note ?? "empty (0 B)"])} />
        <Callout Icon={FileLock} title="Files that cannot be read" total={reply.unreadable} root={reply.root}
          items={unreadable.map((file) => [file.path, file.note ?? "cannot be read"])} />
        <Callout Icon={FolderLock} title="Folders that could not be opened" total={reply.unopened_folders.length}
          root={reply.root} items={reply.unopened_folders.map((folder) => [folder.path, folder.reason])} />
      </div>
    </Section>
  );
}

/** Files or folders a scan could not use, each by its path within the place and with why; long lists fold. */
function Callout({ Icon, title, total, root, items }: {
  Icon: LucideIcon;
  title: string;
  total: number;
  root: string;
  items: [path: string, reason: string][];
}) {
  const [all, setAll] = useState(false);
  if (!total && !items.length) return null;
  return (
    <div className="rounded-md border border-line bg-surface px-4 py-3">
      <p className="flex items-center gap-2 font-medium">
        <Icon aria-hidden="true" className="size-4 text-bad" />
        {`${title}: ${count(Math.max(total, items.length))}`}
      </p>
      <ul className="mt-2 grid gap-1 text-sm">
        {(all ? items : items.slice(0, SHOWN)).map(([path, reason]) => (
          <li key={path} title={path}>
            <Path path={within(root, path)} />: <span className="text-muted">{reason}</span>
          </li>
        ))}
      </ul>
      {items.length > SHOWN && !all && (
        <button type="button" onClick={() => setAll(true)} className={`${SECONDARY} mt-2`}>
          {`Show all ${count(items.length)}`}
        </button>
      )}
    </div>
  );
}
