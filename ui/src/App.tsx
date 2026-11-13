import { useEffect, useRef } from "react";
import { getJson, type Health } from "./api/client";
import { CrashGuard } from "./components/CrashGuard";
import { SideNav } from "./components/SideNav";
import { HealthNotice, TopBar } from "./components/TopBar";
import { useRecoveries } from "./lib/health";
import { useRoute } from "./lib/route";
import { usePolling } from "./lib/usePolling";
import { CleanupView } from "./views/CleanupView";
import { LibraryView } from "./views/LibraryView";
import { SearchView } from "./views/SearchView";
import { SettingsView } from "./views/SettingsView";
import { StorageView } from "./views/StorageView";
import { ViewerView } from "./views/viewer/ViewerView";

export default function App() {
  const route = useRoute();
  const health = usePolling((signal) => getJson<Health>("/api/health", { signal }).then((r) => r.data), 5_000);
  const recoveries = useRecoveries(health); // after an outage the view loads again, as the notice promises
  const where = route.view === "item" ? `item-${route.id}` : route.view;
  const main = useRef<HTMLElement>(null);
  useFocusOnArrival(main, where);
  return (
    <div className="flex min-h-screen flex-col">
      <TopBar health={health} />
      <div className="flex flex-1 flex-col lg:flex-row">
        <SideNav current={route.view === "item" ? "library" : route.view} />
        <main ref={main} key={recoveries} tabIndex={-1} className="min-w-0 flex-1 px-4 py-6 outline-none md:px-8 md:py-8">
          <HealthNotice health={health} />
          <CrashGuard key={where}>
            {route.view === "storage" ? (
              <StorageView />
            ) : route.view === "search" ? (
              <SearchView q={route.q} health={health.data} />
            ) : route.view === "cleanup" ? (
              <CleanupView />
            ) : route.view === "settings" ? (
              <SettingsView />
            ) : route.view === "item" ? (
              <ViewerView key={route.id} id={route.id} t={route.t} page={route.page} compare={route.compare} />
            ) : (
              <LibraryView />
            )}
          </CrashGuard>
        </main>
      </div>
    </div>
  );
}

/** On moving to another view, puts the keyboard and screen readers on its heading, as a new page would. A view
 * whose heading arrives with its data, such as a recording, gets it a moment later. Not on the first load. */
function useFocusOnArrival(main: React.RefObject<HTMLElement | null>, where: string) {
  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    let tries = 0;
    const timer = window.setInterval(() => {
      const heading = main.current?.querySelector<HTMLElement>("h1");
      if (heading || ++tries > 40) {
        window.clearInterval(timer);
        (heading ?? main.current)?.focus();
      }
    }, 50);
    return () => window.clearInterval(timer);
  }, [main, where]);
}
