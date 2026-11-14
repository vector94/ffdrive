import { Download } from "lucide-react";
import { useEffect, useRef, useState, type MouseEvent } from "react";
import { getJson, messageOf, type FilePreviewReply } from "../../api/client";
import { Message } from "../../components/Notice";
import { size } from "../../lib/format";
import { PRIMARY, SECONDARY } from "../../lib/styles";
import { kindLabel } from "./RelationGraph";

/** The file in the centre of the map: its first pages, its opening text, and a button to download it. The server
 * shows only a file the person signed in may view. */
export function FilePreview({ fileId }: { fileId: number }) {
  const [reply, setReply] = useState<FilePreviewReply | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [refused, setRefused] = useState<string | null>(null);
  const checked = useRef(false); // the download was checked: the next click saves it

  /** Asks first whether the file can be downloaded, so a refusal shows here and is never saved under its name. */
  async function download(event: MouseEvent<HTMLAnchorElement>) {
    if (checked.current) {
      checked.current = false;
      return;
    }
    event.preventDefault();
    const link = event.currentTarget;
    setRefused(null);
    try {
      await getJson(`/api/files/${fileId}/extractable`);
      checked.current = true;
      link.click();
    } catch (failure) {
      setRefused(messageOf(failure));
    }
  }

  useEffect(() => {
    const stop = new AbortController();
    setReply(null);
    setProblem(null);
    setRefused(null);
    getJson<FilePreviewReply>(`/api/files/${fileId}/preview`, { signal: stop.signal })
      .then((answer) => setReply(answer.data))
      .catch((failure) => {
        if (!stop.signal.aborted) setProblem(messageOf(failure));
      });
    return () => stop.abort();
  }, [fileId]);

  return (
    <aside aria-label="Preview" className="self-start rounded-md border border-line bg-surface px-4 py-3">
      {problem ? (
        <p role="alert" className="text-sm text-bad"><Message text={`It cannot be previewed: ${problem}`} /></p>
      ) : !reply ? (
        <p className="text-sm text-muted" role="status">Drawing the preview…</p>
      ) : (
        <>
          <h3 className="font-semibold break-all">{reply.name}</h3>
          <p className="text-sm text-muted break-all">
            {`${kindLabel(reply.kind)} · ${size(reply.size_bytes)} · ${reply.place} / ${reply.path}`}
          </p>
          {reply.pages !== null && (
            <p className="text-sm text-muted">{`${reply.pages} ${reply.pages === 1 ? "page" : "pages"}`}</p>
          )}
          {reply.pictures > 0 && (
            <ol className="mt-3 grid max-h-[28rem] gap-2 overflow-y-auto">
              {Array.from({ length: reply.pictures }, (_, i) => (
                <li key={i}>
                  <img src={`/api/files/${reply.file_id}/pages/${i + 1}`} alt={`Page ${i + 1} of ${reply.name}`}
                    loading="lazy" className="w-full rounded border border-line" />
                </li>
              ))}
            </ol>
          )}
          {reply.text && <p className="mt-3 line-clamp-[12] text-sm leading-6">{reply.text}</p>}
          {reply.note && <p className="mt-3 text-sm text-muted">{reply.note}</p>}
          <div className="mt-4 flex flex-wrap gap-2">
            <a href={`/api/files/${reply.file_id}/download`} download={reply.name} className={PRIMARY}
              onClick={(event) => void download(event)}>
              <Download aria-hidden="true" className="size-4" />
              Download
            </a>
            {reply.library_link && <a href={reply.library_link} className={SECONDARY}>Open in the Library</a>}
          </div>
          {refused && (
            <p role="alert" className="mt-2 text-sm text-bad"><Message text={`It cannot be downloaded: ${refused}`} /></p>
          )}
        </>
      )}
    </aside>
  );
}
