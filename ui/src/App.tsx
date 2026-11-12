import { getJson, type Health } from "./api/client";
import { SideNav } from "./components/SideNav";
import { HealthNotice, TopBar } from "./components/TopBar";
import { useRecoveries } from "./lib/health";
import { useRoute } from "./lib/route";
import { usePolling } from "./lib/usePolling";
import { LibraryView } from "./views/LibraryView";
import { StorageView } from "./views/StorageView";
import { ViewerView } from "./views/viewer/ViewerView";

export default function App() {
  const route = useRoute();
  const health = usePolling((signal) => getJson<Health>("/api/health", { signal }).then((r) => r.data), 5_000);
  const recoveries = useRecoveries(health); // after an outage the view loads again, as the notice promises
  return (
    <div className="flex min-h-screen flex-col">
      <TopBar health={health} />
      <div className="flex flex-1 flex-col md:flex-row">
        <SideNav current={route.view === "storage" ? "storage" : "library"} />
        <main key={recoveries} className="min-w-0 flex-1 px-4 py-6 md:px-8 md:py-8">
          <HealthNotice health={health} />
          {route.view === "storage" ? (
            <StorageView />
          ) : route.view === "item" ? (
            <ViewerView key={route.id} id={route.id} t={route.t} />
          ) : (
            <LibraryView />
          )}
        </main>
      </div>
    </div>
  );
}
