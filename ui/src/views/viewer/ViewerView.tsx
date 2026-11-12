import { ArrowLeft } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { ApiError, getJson, type Document, type LogEntry, type RecordingDocument } from "../../api/client";
import { Failure } from "../../components/Failure";
import { clock, count, placesText, size } from "../../lib/format";
import { scrollIntoContainer } from "../../lib/scroll";
import { usePolling } from "../../lib/usePolling";
import { CheckPanel } from "./CheckPanel";
import { Filmstrip } from "./Filmstrip";
import { Pages } from "./Pages";
import { sectionAt } from "./sections";
import { SlideStage } from "./SlideStage";
import { Transcript } from "./Transcript";

/** One file, read in order: a recording as its sections in time, or a PDF, document or picture as its pages. */
export function ViewerView({ id, t }: { id: number; t: number | null }) {
  const doc = usePolling((signal) => getJson<Document>(`/api/items/${id}`, { signal }).then((r) => r.data), 0, false);
  if (doc.error) {
    const missing = doc.error instanceof ApiError && doc.error.status === 404;
    return (
      <div>
        <Back />
        {missing ? <p className="mt-4 text-bad">This file is not in the library.</p>
          : <Failure what="This file" error={doc.error} className="mt-4" />}
      </div>
    );
  }
  if (!doc.data) return <p className="text-muted">Loading…</p>;
  return (
    <div>
      <Header doc={doc.data} />
      {doc.data.kind === "recording" ? <RecordingViewer doc={doc.data} t={t} /> : <Pages doc={doc.data} />}
    </div>
  );
}

function Back() {
  return (
    <a href="#/library" className="inline-flex items-center gap-1 text-sm text-muted hover:text-cobalt">
      <ArrowLeft aria-hidden="true" className="size-4" />
      Library
    </a>
  );
}

/** The file's name, where it came from, its length and its size before and after. */
function Header({ doc }: { doc: Document }) {
  const item = doc.item;
  const from = placesText(item.places);
  return (
    <header className="mb-6">
      <Back />
      <h1 tabIndex={-1} className="mt-2 text-[22px] font-semibold tracking-tight break-all">{doc.name}</h1>
      <p className="mt-1 flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted tabular-nums">
        {from && <span>{from === "Quick upload" ? from : `From ${from}`}</span>}
        {item.kind === "recording" ? (
          <>
            {item.duration_s !== null && <span>{clock(item.duration_s)}</span>}
            <span>
              {item.size_after === null ? size(item.size_before) : `${size(item.size_before)} → ${size(item.size_after)}`}
            </span>
          </>
        ) : (
          <>
            <span>{`${count(item.pages)} ${item.pages === 1 ? "page" : "pages"}`}</span>
            <span>{size(item.size_before)}</span>
          </>
        )}
      </p>
    </header>
  );
}

const TABS = [["transcript", "Transcript"], ["check", "Check"]] as const;
type Tab = (typeof TABS)[number][0];

function RecordingViewer({ doc, t }: { doc: RecordingDocument; t: number | null }) {
  const sections = doc.sections;
  const [selected, setSelected] = useState(() => sectionAt(sections, t));
  const [tab, setTab] = useState<Tab>("transcript");
  const log = usePolling(
    (signal) => getJson<LogEntry[]>(`/api/items/${doc.id}/log`, { signal }).then((r) => r.data), 0, false);
  const ids = useId();
  const transcriptPanel = useRef<HTMLDivElement>(null);
  const checkPanel = useRef<HTMLDivElement>(null);
  const fromTranscript = useRef(false); // a sentence was clicked: its list stays where it is
  useEffect(() => {
    if (tab !== "transcript") return;
    if (fromTranscript.current) {
      fromTranscript.current = false; // a sentence was clicked: its list stays where it is
      return;
    }
    scrollIntoContainer(transcriptPanel.current); // the section's first sentence
  }, [selected, tab]);
  useEffect(() => {
    if (tab === "check") scrollIntoContainer(checkPanel.current); // the section's own entry in the log
  }, [selected, tab, log.data]);

  useEffect(() => {
    if (t !== null) setSelected(sectionAt(sections, t)); // a new time in the address, such as a link
  }, [t, sections]);

  const select = useCallback((index: number, from?: "transcript") => {
    if (index < 0 || index >= sections.length) return;
    fromTranscript.current = from === "transcript";
    setSelected(index);
    // the address opens this section again; rounded up, so it still falls inside it
    history.replaceState(null, "", `#/library/${doc.id}?t=${Math.ceil(sections[index].start * 10) / 10}`);
  }, [doc.id, sections]);

  useEffect(() => {
    function move(event: KeyboardEvent) {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const target = event.target instanceof Element ? event.target : null;
      if (target?.closest("input, textarea, select, [contenteditable='true'], [role='tablist']")) return;
      event.preventDefault();
      select(selected + (event.key === "ArrowRight" ? 1 : -1));
    }
    window.addEventListener("keydown", move);
    return () => window.removeEventListener("keydown", move);
  }, [select, selected]);

  function tabKeys(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const next: Tab = tab === "transcript" ? "check" : "transcript";
    setTab(next);
    document.getElementById(`${ids}-${next}-tab`)?.focus();
  }

  const found = sections.length > 0; // with nothing found, the Check tab still says why
  return (
    <div className={`grid gap-6 ${found
      ? "lg:grid-cols-[9.5rem_minmax(0,1fr)_18rem] 2xl:grid-cols-[11rem_minmax(0,1fr)_24rem]"
      : "lg:grid-cols-[minmax(0,1fr)_18rem] 2xl:grid-cols-[minmax(0,1fr)_24rem]"}`}>
      {found ? (
        <>
          <Filmstrip sections={sections} selected={selected} onSelect={select} />
          <SlideStage section={sections[selected]} index={selected} count={sections.length} onSelect={select} />
        </>
      ) : (
        <p className="text-muted">Nothing was found in this recording.</p>
      )}
      <aside className="min-w-0 lg:sticky lg:top-4 lg:self-start">
        <div role="tablist" aria-label="Transcript or check" onKeyDown={tabKeys} className="flex border-b border-line">
          {TABS.map(([key, label]) => (
            <button key={key} type="button" role="tab" id={`${ids}-${key}-tab`} aria-selected={tab === key}
              aria-controls={`${ids}-${key}-panel`} tabIndex={tab === key ? 0 : -1} onClick={() => setTab(key)}
              className={`-mb-px border-b-2 px-4 py-2 text-sm ${
                tab === key ? "border-cobalt font-semibold text-cobalt" : "border-transparent text-muted hover:text-ink"}`}>
              {label}
            </button>
          ))}
        </div>
        <div ref={transcriptPanel} role="tabpanel" id={`${ids}-transcript-panel`}
          aria-labelledby={`${ids}-transcript-tab`} tabIndex={0} hidden={tab !== "transcript"}
          className="mt-3 lg:max-h-[calc(100vh-16rem)] lg:overflow-y-auto lg:pr-1">
          <Transcript sections={sections} selected={selected} onSelect={(index) => select(index, "transcript")} />
        </div>
        <div ref={checkPanel} role="tabpanel" id={`${ids}-check-panel`} aria-labelledby={`${ids}-check-tab`}
          tabIndex={0} hidden={tab !== "check"} className="mt-3 lg:max-h-[calc(100vh-16rem)] lg:overflow-y-auto lg:pr-1">
          <CheckPanel log={log.data} error={log.error} section={sections[selected] ?? null} />
        </div>
      </aside>
    </div>
  );
}
