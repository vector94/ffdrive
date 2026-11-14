import { useState } from "react";
import { getJson, messageOf, sendJson, type ImportantFileReply } from "../../api/client";
import { Failure } from "../../components/Failure";
import { Message } from "../../components/Notice";
import { Path } from "../../components/Path";
import { Section } from "../../components/Section";
import { announceChange, useChanges } from "../../lib/changes";
import { count, size, within } from "../../lib/format";
import { SECONDARY } from "../../lib/styles";
import { usePolling } from "../../lib/usePolling";

/** The files marked important, each with its path within its place (`roots`: each place's folder, by name), its
 * owner and the note saying why. Clean-up never proposes anything for them. The admin can unmark one here, mark a
 * whole folder on the space map, and lock a single file with a note on the Settings page. */
export function ImportantFiles({ roots }: { roots: Map<string, string> }) {
  const files = usePolling(
    (signal) => getJson<ImportantFileReply[]>("/api/cleanup/important", { signal }).then((r) => r.data), 15_000);
  useChanges(files.reload); // marked on the space map or on the Settings page: listed at once
  const [working, setWorking] = useState<number | null>(null);
  const [said, setSaid] = useState<{ text: string; problem: boolean } | null>(null);
  const rows = files.data ?? [];
  const nameOf = (file: ImportantFileReply) => file.path.split("/").pop() ?? file.path;

  async function unmark(file: ImportantFileReply) {
    setWorking(file.file_id);
    setSaid(null);
    try {
      await sendJson<ImportantFileReply>("POST", "/api/cleanup/important", { path: file.path, important: false });
      setSaid({ text: `${nameOf(file)} is no longer marked important.`, problem: false });
      files.reload();
      announceChange(); // the clean-up proposals follow
    } catch (failure) {
      setSaid({ text: messageOf(failure), problem: true });
    } finally {
      setWorking(null);
    }
  }

  return (
    <Section title="Important files">
      <p className="mb-3 max-w-3xl text-sm text-muted">
        Files marked important. Clean-up never proposes anything for them. Mark a whole folder on the space map
        below, or lock a single file with a note on the Settings page.
      </p>
      {files.error ? <Failure what="The important files" error={files.error} className="mb-3" /> : null}
      {said && (
        <p role={said.problem ? "alert" : "status"} className={`mb-3 text-sm ${said.problem ? "text-bad" : ""}`}>
          {said.problem ? <Message text={said.text} /> : said.text}
        </p>
      )}
      {files.data && rows.length === 0 && <p className="text-muted">No file is marked important.</p>}
      <ul className="grid gap-2">
        {rows.map((file) => (
          <li key={file.file_id}
            className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-line bg-surface px-4 py-3">
            <div className="min-w-0">
              <p className="font-medium break-all">{nameOf(file)}</p>
              <p className="text-sm text-muted" title={file.path}>
                <span className="mr-2">{file.place_name}</span>
                <Path path={within(roots.get(file.place_name), file.path)} />
              </p>
              <p className="text-sm text-muted tabular-nums">
                {[size(file.size_bytes), file.owner && `owner ${file.owner}`, file.important_note]
                  .filter(Boolean).join(" · ")}
              </p>
            </div>
            <button type="button" className={SECONDARY} disabled={working !== null}
              aria-label={`Unmark ${nameOf(file)} as important`} onClick={() => void unmark(file)}>
              Unmark
            </button>
          </li>
        ))}
      </ul>
      {rows.length > 0 && (
        <p className="mt-4 text-sm text-muted tabular-nums">{`${count(rows.length)} ${rows.length === 1 ? "file" : "files"}`}</p>
      )}
    </Section>
  );
}
