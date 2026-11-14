import { Activity, ArrowLeft, Film, Presentation, ScanText } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { ApiError, getJson, type Document, type LogEntry, type PdfDocument, type RecordingDocument } from "../../api/client";
import { Failure } from "../../components/Failure";
import { TabList } from "../../components/Tabs";
import { APP_PLACE, clock, day, pagesText, placesText, size } from "../../lib/format";
import { timeParam } from "../../lib/route";
import { scrollIntoContainer } from "../../lib/scroll";
import { usePolling } from "../../lib/usePolling";
import { AudioBar } from "./AudioBar";
import { CheckPanel } from "./CheckPanel";
import { Filmstrip } from "./Filmstrip";
import { PdfPages } from "./Pages";
import { RelatedPanel } from "./RelatedPanel";
import { RevisionDiff } from "./RevisionDiff";
import { sectionAt } from "./sections";
import { SlideStage } from "./SlideStage";
import { Transcript } from "./Transcript";

/** One file, read in order: a recording as its sections in time, a PDF, a document or a picture as its pages, or a
 * deck as its slides; with what else it is related to and, for a document, its other versions to compare it with.
 * For an admin, a recording also shows why processing decided what it did (Check). */
export function ViewerView({ id, t, page = null, compare = null, admin }: {
  id: number;
  t: number | null;
  page?: number | null; // a document's page to mark
  compare?: number | null; // another version of a document to compare it with
  admin: boolean;
}) {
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
      {doc.data.kind === "recording"
        ? <RecordingViewer doc={doc.data} t={t} admin={admin} />
        : <DocumentViewer doc={doc.data} page={page} compare={compare} />}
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

const DATE_SOURCES = {
  metadata: "from inside the file", filename: "from its name", file_mtime: "from when the file was last changed",
  unknown: "",
} as const;

/** The file's name, where it came from, its length or pages, its size before and after, and for a document its
 * revision and its date with where that date came from. A recording in continuous motion says so. */
function Header({ doc }: { doc: Document }) {
  const item = doc.item;
  const from = placesText(item.places);
  return (
    <header className="mb-6">
      <Back />
      <h1 tabIndex={-1} className="mt-2 text-[22px] font-semibold tracking-tight break-all">{doc.name}</h1>
      <p className="mt-1 flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted tabular-nums">
        {from && <span>{from === APP_PLACE ? from : `From ${from}`}</span>}
        {item.kind === "recording"
          ? item.duration_s !== null && <span>{clock(item.duration_s)}</span>
          : <span>{pagesText(item.kind, item.pages)}</span>}
        <span>
          {item.size_after === null ? size(item.size_before) : `${size(item.size_before)} → ${size(item.size_after)}`}
        </span>
        {item.kind !== "recording" && item.revision && <span>{`Rev ${item.revision}`}</span>}
        {item.kind !== "recording" && item.doc_date && (
          <span>
            {`Dated ${day(item.doc_date)}${DATE_SOURCES[item.date_source] ? `, ${DATE_SOURCES[item.date_source]}` : ""}`}
          </span>
        )}
        {item.kind === "recording" && item.has_audio && <span>Speech kept as sound</span>}
      </p>
      {item.kind === "recording" && (
        <div className="mt-2.5 flex flex-wrap items-center gap-2 text-xs">
          <a
            href={`/api/items/${doc.id}/reconstruct.mp4`}
            download
            className="inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1 font-medium text-ink hover:border-cobalt hover:text-cobalt"
          >
            <Film aria-hidden="true" className="size-3.5" />
            Reconstruct .mp4
          </a>
          <a
            href={`/api/items/${doc.id}/reconstruct.mp4?metadata_only=true`}
            download
            className="inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1 text-muted hover:border-cobalt hover:text-cobalt"
            title="Synthesize a playable 720p video strictly from text and timing metadata, ignoring any saved slides or audio"
          >
            Metadata-only .mp4
          </a>
          <a
            href={`/api/items/${doc.id}/slides?format=pptx`}
            download
            className="inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1 font-medium text-ink hover:border-cobalt hover:text-cobalt"
            title="Smart Slide Creator: generate an editable widescreen PowerPoint deck with key takeaways and speaker notes"
          >
            <Presentation aria-hidden="true" className="size-3.5" />
            Smart .pptx deck
          </a>
          <a
            href={`/api/items/${doc.id}/slides?format=pdf`}
            download
            className="inline-flex items-center gap-1.5 rounded-md border border-line bg-surface px-2.5 py-1 text-muted hover:border-cobalt hover:text-cobalt"
            title="Smart Slide Creator: generate a clean PDF presentation deck from this recording"
          >
            Smart .pdf deck
          </a>
        </div>
      )}
      {item.kind === "pptx" && item.drawn_from_text && (
        <p className="mt-3 flex max-w-3xl items-start gap-2 rounded-md border border-warn/40 bg-surface px-3 py-2 text-sm">
          <ScanText aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warn" />
          These slides' pictures were drawn from their text, because LibreOffice was not installed when the deck was
          added: its pictures, charts and diagrams are missing from them. Install LibreOffice, then delete the deck
          and add it again.
        </p>
      )}
      {item.kind === "recording" && item.motion_warning && (
        <p className="mt-3 flex max-w-3xl items-start gap-2 rounded-md border border-warn/40 bg-surface px-3 py-2 text-sm">
          <Activity aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-warn" />
          Much of this recording shows continuous motion, such as a screen demo: the slides kept may miss what moved.
        </p>
      )}
    </header>
  );
}

const RECORDING_TABS = [["transcript", "Transcript"], ["related", "Related"], ["check", "Check"]] as const;
type RecordingTab = (typeof RECORDING_TABS)[number][0];
const READING_TABS = RECORDING_TABS.filter(([key]) => key !== "check"); // a user's: the processing log is an admin's

function RecordingViewer({ doc, t, admin }: { doc: RecordingDocument; t: number | null; admin: boolean }) {
  const sections = doc.sections;
  const [selected, setSelected] = useState(() => sectionAt(sections, t));
  const [tab, setTab] = useState<RecordingTab>("transcript");
  const [follow, setFollow] = useState(true); // the slide on screen follows the sound
  const log = usePolling((signal) => (admin // a user's page never asks for the log: only an admin may read it
    ? getJson<LogEntry[]>(`/api/items/${doc.id}/log`, { signal }).then((r) => r.data)
    : Promise.resolve(undefined)), 0, false);
  const ids = useId();
  const audio = useRef<HTMLAudioElement>(null);
  const transcriptPanel = useRef<HTMLDivElement>(null);
  const checkPanel = useRef<HTMLDivElement>(null);
  const fromTranscript = useRef(false); // a sentence was clicked: its list stays where it is
  // A sentence chosen that starts before its section: from that start until the section begins, the sound is still
  // playing that sentence, so its section stays on screen.
  const leadIn = useRef<number | null>(null);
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
    if (t === null) return;
    setSelected(sectionAt(sections, t)); // a new time in the address, such as a link
    if (audio.current) audio.current.currentTime = t;
  }, [t, sections]);

  /** Show a section. Chosen by hand, the sound moves there too: to the sentence chosen, or the section's start. */
  const select = useCallback((index: number, from?: "transcript" | "sound", at?: number) => {
    if (index < 0 || index >= sections.length) return;
    fromTranscript.current = from === "transcript";
    leadIn.current = from === "transcript" && at !== undefined && at < sections[index].start ? at : null;
    setSelected(index);
    // the address opens this section again; rounded up, so it still falls inside it
    history.replaceState(null, "", `#/library/${doc.id}?t=${timeParam(sections[index].start)}`);
    if (from !== "sound" && audio.current) audio.current.currentTime = at ?? sections[index].start;
  }, [doc.id, sections]);

  function hear(seconds: number) {
    if (!follow) return;
    const start = leadIn.current;
    if (start !== null && seconds >= start && seconds < sections[selected].start) return; // the chosen sentence
    leadIn.current = null;
    const index = sectionAt(sections, seconds);
    if (index !== selected) select(index, "sound");
  }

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

  const found = sections.length > 0; // with nothing found, the Check tab still says why
  const panel = (key: RecordingTab) => ({
    role: "tabpanel", id: `${ids}-${key}-panel`, "aria-labelledby": `${ids}-${key}-tab`, tabIndex: 0,
    hidden: tab !== key, className: "mt-3 lg:max-h-[calc(100vh-16rem)] lg:overflow-y-auto lg:pr-1",
  });
  return (
    <div>
      {doc.item.has_audio && (
        <AudioBar audio={audio} src={`/api/items/${doc.id}/audio`} duration={doc.item.duration_s ?? 0} follow={follow}
          onFollowChange={setFollow} onTime={hear} />
      )}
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
          <TabList label={admin ? "Transcript, related files or check" : "Transcript or related files"}
            tabs={admin ? RECORDING_TABS : READING_TABS} current={tab} onChange={setTab} prefix={ids} />
          <div ref={transcriptPanel} {...panel("transcript")}>
            <Transcript sections={sections} selected={selected}
              onSelect={(index, start) => select(index, "transcript", start)} />
          </div>
          <div {...panel("related")}>
            {tab === "related" && <RelatedPanel id={doc.id} document={false} />}
          </div>
          {admin && (
            <div ref={checkPanel} {...panel("check")}>
              <CheckPanel log={log.data} error={log.error} section={sections[selected] ?? null} />
            </div>
          )}
        </aside>
      </div>
    </div>
  );
}

type DocumentTab = "pages" | "related" | "compare";

/** A PDF's pages or a deck's slides; what is related to it; and its comparison with another version. */
function DocumentViewer({ doc, page, compare }: { doc: PdfDocument; page: number | null; compare: number | null }) {
  const [tab, setTab] = useState<DocumentTab>(compare !== null ? "compare" : "pages");
  const ids = useId();
  useEffect(() => {
    if (compare !== null) setTab("compare"); // "Compare with this version" was chosen
  }, [compare]);
  useEffect(() => {
    if (page !== null) setTab("pages"); // a link to one of its pages
  }, [page]);
  const tabs = [["pages", doc.kind === "pptx" ? "Slides" : "Pages"], ["related", "Related"],
    ["compare", "Compare versions"]] as const;
  const panel = (key: DocumentTab) => ({
    role: "tabpanel", id: `${ids}-${key}-panel`, "aria-labelledby": `${ids}-${key}-tab`, hidden: tab !== key,
    className: key === "pages" ? "mt-5" : "mt-5 max-w-6xl",
  });
  return (
    <div>
      <TabList label="Pages, related files or versions" tabs={tabs} current={tab} onChange={setTab} prefix={ids} />
      <div {...panel("pages")}>
        <PdfPages doc={doc} page={page} />
      </div>
      <div {...panel("related")}>
        {tab === "related" && <div className="max-w-3xl"><RelatedPanel id={doc.id} document /></div>}
      </div>
      <div {...panel("compare")}>
        {tab === "compare" && (compare !== null ? <RevisionDiff key={compare} id={doc.id} other={compare} /> : (
          <div className="max-w-3xl">
            <p className="mb-3 text-sm text-muted">
              Choose another version of this document to compare it with, slide by slide.
            </p>
            <RelatedPanel id={doc.id} document versionsOnly />
          </div>
        ))}
      </div>
    </div>
  );
}
