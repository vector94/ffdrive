import { FileLock, FileX, FolderLock, LoaderCircle, type LucideIcon } from "lucide-react";
import { useId, useState, type FormEvent, type ReactNode } from "react";
import { messageOf, sendJson, type FlaggedFile, type PlaceKind, type ScanReply } from "../../api/client";
import { Message } from "../../components/Notice";
import { Path } from "../../components/Path";
import { Section } from "../../components/Section";
import { count, size } from "../../lib/format";

const KINDS: { value: PlaceKind | ""; label: string }[] = [
  { value: "", label: "Same as before, or Folder" },
  { value: "shared_site", label: "Shared site" },
  { value: "personal_drive", label: "Personal drive" },
  { value: "recording_platform", label: "Recording platform" },
  { value: "folder", label: "Folder" },
];

const INPUT = "w-full rounded-md border border-line bg-surface px-3 py-2 text-[15px] placeholder:text-muted/70";

/** Scans a folder as a place. The server reads and counts what it holds, and changes nothing in it. */
export function ScanForm({ onScanned }: { onScanned: (reply: ScanReply) => void }) {
  const [path, setPath] = useState("");
  const [name, setName] = useState("");
  const [kind, setKind] = useState<PlaceKind | "">("");
  const [busy, setBusy] = useState(false);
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
          <input id={ids.path} className={INPUT} value={path} onChange={(e) => setPath(e.target.value)} required
            placeholder="/Volumes/Team/Projects" autoComplete="off" spellCheck={false} />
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
          className="inline-flex items-center justify-center gap-2 rounded-md bg-cobalt px-5 py-2 text-[15px] font-semibold text-white hover:bg-cobalt/90 disabled:opacity-70"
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
    </Section>
  );
}

function Field({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      {children}
    </div>
  );
}

const SHOWN = 20; // the first items of a long list; the rest are counted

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
        <Callout Icon={FileX} title="Empty files" total={reply.empty}
          items={empty.map((file) => [file.path, file.note ?? "empty (0 B)"])} />
        <Callout Icon={FileLock} title="Files that cannot be read" total={reply.unreadable}
          items={unreadable.map((file) => [file.path, file.note ?? "cannot be read"])} />
        <Callout Icon={FolderLock} title="Folders that could not be opened" total={reply.unopened_folders.length}
          items={reply.unopened_folders.map((folder) => [folder.path, folder.reason])} />
      </div>
    </Section>
  );
}

function Callout({ Icon, title, total, items }: {
  Icon: LucideIcon;
  title: string;
  total: number;
  items: [path: string, reason: string][];
}) {
  if (!total && !items.length) return null;
  return (
    <div className="rounded-md border border-line bg-surface px-4 py-3">
      <p className="flex items-center gap-2 font-medium">
        <Icon aria-hidden="true" className="size-4 text-bad" />
        {`${title}: ${count(Math.max(total, items.length))}`}
      </p>
      <ul className="mt-2 grid gap-1 text-sm">
        {items.slice(0, SHOWN).map(([path, reason]) => (
          <li key={path}>
            <Path path={path} />: <span className="text-muted">{reason}</span>
          </li>
        ))}
        {items.length > SHOWN && <li className="text-muted">{`and ${count(items.length - SHOWN)} more`}</li>}
      </ul>
    </div>
  );
}
