import { Search } from "lucide-react";

export type Choices = { kind: "all" | "recordings" | "documents" | "pictures"; place: string; older: boolean };

/** The one box: a keyword, a subject, a question or a request; with the kind of file, the place, older versions, and
 * View as to preview another viewer's access list. */
export function SearchBox({ text, onText, choices, onChoices, viewAs, onViewAs, onSubmit, allowEmptySubmit = false,
  places, busy }: {
  text: string;
  onText: (text: string) => void;
  choices: Choices;
  onChoices: (choices: Choices) => void;
  viewAs: string;
  onViewAs: (viewer: string) => void;
  onSubmit: (text: string) => void;
  allowEmptySubmit?: boolean;
  places: string[];
  busy: boolean;
}) {
  return (
    <form
      role="search"
      onSubmit={(event) => {
        event.preventDefault();
        if (text.trim() || allowEmptySubmit) onSubmit(text.trim());
      }}
      className="grid gap-3"
    >
      <div className="flex gap-2">
        <label className="sr-only" htmlFor="search-text">Search the files</label>
        <input id="search-text" type="search" value={text} onChange={(event) => onText(event.target.value)}
          placeholder="A word, a subject, or a question such as: When does the launch move?"
          className="min-w-0 flex-1 rounded-md border border-line bg-surface px-3 py-2 text-[15px]" />
        <button type="submit" disabled={busy}
          className="flex items-center gap-2 rounded-md bg-cobalt px-4 py-2 font-medium text-white disabled:opacity-60">
          <Search aria-hidden="true" className="size-4" />
          Search
        </button>
      </div>
      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 text-sm text-muted">
        <label className="flex items-center gap-2">
          Files
          <select value={choices.kind}
            onChange={(event) => onChoices({ ...choices, kind: event.target.value as Choices["kind"] })}
            className="rounded-md border border-line bg-surface px-2 py-1 text-ink">
            <option value="all">All</option>
            <option value="recordings">Recordings</option>
            <option value="documents">Documents</option>
            <option value="pictures">Pictures</option>
          </select>
        </label>
        {places.length > 0 && (
          <label className="flex items-center gap-2">
            Place
            <select value={choices.place} onChange={(event) => onChoices({ ...choices, place: event.target.value })}
              className="rounded-md border border-line bg-surface px-2 py-1 text-ink">
              <option value="">All places</option>
              {places.map((place) => <option key={place} value={place}>{place}</option>)}
            </select>
          </label>
        )}
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={choices.older}
            onChange={(event) => onChoices({ ...choices, older: event.target.checked })} />
          Include older versions
        </label>
        <label className="flex items-center gap-2">
          View as
          <input type="text" value={viewAs} onChange={(event) => onViewAs(event.target.value)}
            placeholder="Default access" autoComplete="off" spellCheck={false}
            className="w-36 rounded-md border border-line bg-surface px-2 py-1 text-ink placeholder:text-muted" />
        </label>
      </div>
    </form>
  );
}
