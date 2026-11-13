import { HardDrive, Library, Search, Settings2, Shrink } from "lucide-react";

const VIEWS = [
  { view: "library", label: "Library", Icon: Library },
  { view: "search", label: "Search", Icon: Search },
  { view: "storage", label: "Storage", Icon: HardDrive },
  { view: "cleanup", label: "Clean-up", Icon: Shrink },
  { view: "settings", label: "Settings", Icon: Settings2 },
] as const;

/** The views that work today, and only those. */
export function SideNav({ current }: { current: (typeof VIEWS)[number]["view"] }) {
  return (
    <nav aria-label="Views" className="border-b border-line bg-surface lg:w-52 lg:shrink-0 lg:border-r lg:border-b-0">
      <ul className="flex gap-1 px-3 py-2 lg:flex-col lg:py-5">
        {VIEWS.map(({ view, label, Icon }) => {
          const here = view === current;
          return (
            <li key={view}>
              <a
                href={`#/${view}`}
                aria-current={here ? "page" : undefined}
                className={`flex items-center gap-2.5 rounded-md px-3 py-2 text-[15px] ${
                  here ? "bg-cobalt-soft font-semibold text-cobalt" : "text-muted hover:bg-paper hover:text-ink"
                }`}
              >
                <Icon aria-hidden="true" className="size-[18px]" />
                {label}
              </a>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
