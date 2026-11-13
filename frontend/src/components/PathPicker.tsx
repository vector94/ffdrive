import { Folder, FileText, ArrowUp } from "lucide-react";
import { useEffect, useId, useState } from "react";
import { getJson, messageOf, type BrowseEntryReply, type BrowseReply } from "../api/client";
import { Message } from "./Notice";
import { size } from "../lib/format";
import { PRIMARY, SECONDARY } from "../lib/styles";

/** Modal browser for picking a local folder or file on this laptop without typing its full path. */
export function PathPicker({ open, title, initialPath = "", allowFiles, onChoose, onClose }: {
  open: boolean;
  title: string;
  initialPath?: string;
  allowFiles: boolean;
  onChoose: (path: string, kind: "folder" | "file") => void;
  onClose: () => void;
}) {
  const titleId = useId();
  const [listing, setListing] = useState<BrowseReply | null>(null);
  const [selectedFile, setSelectedFile] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  async function load(target: string, fallbackToHome = false) {
    setLoading(true);
    setProblem(null);
    try {
      const query = target ? `?path=${encodeURIComponent(target)}` : "";
      const reply = await getJson<BrowseReply>(`/api/fs/browse${query}`);
      setListing(reply.data);
      setSelectedFile(allowFiles ? (reply.data.selected_file ?? null) : null);
    } catch (failure) {
      if (fallbackToHome && target) {
        await load("", false);
        return;
      }
      setProblem(messageOf(failure));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (!open) return;
    void load(initialPath.trim(), true);
  }, [open]);

  if (!open) return null;

  const entries: BrowseEntryReply[] = listing
    ? listing.entries.filter((entry) => allowFiles || entry.kind === "folder")
    : [];

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-ink/40 p-4">
      <div role="dialog" aria-modal="true" aria-labelledby={titleId}
        className="flex max-h-[80vh] w-full max-w-2xl flex-col rounded-lg border border-line bg-paper p-5 shadow-lg">
        <div className="flex items-center justify-between gap-4">
          <h2 id={titleId} className="text-lg font-semibold">{title}</h2>
          <button type="button" onClick={onClose} className={SECONDARY}>Close</button>
        </div>

        {listing && (
          <div className="mt-3 flex items-center gap-2">
            <button type="button" disabled={!listing.parent || loading}
              onClick={() => listing.parent && void load(listing.parent)}
              className={SECONDARY} aria-label="Parent folder">
              <ArrowUp aria-hidden="true" className="size-4" />
              Up
            </button>
            <p className="min-w-0 flex-1 truncate rounded border border-line bg-surface px-3 py-1.5 font-mono text-sm"
              title={listing.path}>
              {listing.path}
            </p>
          </div>
        )}

        {problem && (
          <p role="alert" className="mt-3 text-sm text-bad"><Message text={problem} /></p>
        )}

        <div className="mt-3 min-h-48 flex-1 overflow-y-auto rounded-md border border-line bg-surface">
          {loading && !listing ? (
            <p className="p-4 text-sm text-muted">Loading…</p>
          ) : entries.length === 0 ? (
            <p className="p-4 text-sm text-muted">
              {allowFiles ? "No visible folders or files in this folder." : "No subfolders in this folder."}
            </p>
          ) : (
            <ul className="divide-y divide-line text-sm" aria-label="Folder contents">
              {entries.map((entry) => {
                const isSelected = selectedFile === entry.path;
                return (
                  <li key={entry.path}>
                    {entry.kind === "folder" ? (
                      <button type="button" onClick={() => void load(entry.path)}
                        className="flex w-full items-center gap-2.5 px-3 py-2 text-left hover:bg-paper">
                        <Folder aria-hidden="true" className="size-4 shrink-0 text-cobalt" />
                        <span className="truncate font-medium">{`${entry.name}/`}</span>
                      </button>
                    ) : (
                      <button type="button" onClick={() => setSelectedFile(entry.path)}
                        onDoubleClick={() => onChoose(entry.path, "file")}
                        aria-pressed={isSelected}
                        className={`flex w-full items-center justify-between gap-3 px-3 py-2 text-left ${
                          isSelected ? "bg-cobalt-soft font-medium text-cobalt" : "hover:bg-paper"
                        }`}>
                        <span className="flex min-w-0 items-center gap-2.5">
                          <FileText aria-hidden="true" className="size-4 shrink-0 text-muted" />
                          <span className="truncate">{entry.name}</span>
                        </span>
                        {entry.size_bytes !== null && entry.size_bytes !== undefined && (
                          <span className="shrink-0 text-xs text-muted tabular-nums">{size(entry.size_bytes)}</span>
                        )}
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        <div className="mt-4 flex flex-wrap items-center justify-end gap-2">
          {listing && (
            <button type="button" className={allowFiles && selectedFile ? SECONDARY : PRIMARY}
              onClick={() => onChoose(listing.path, "folder")}>
              Choose this folder
            </button>
          )}
          {allowFiles && selectedFile && (
            <button type="button" className={PRIMARY} onClick={() => onChoose(selectedFile, "file")}>
              {`Choose ${selectedFile.split(/[\\/]/).pop() || "file"}`}
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
