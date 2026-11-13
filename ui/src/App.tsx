import { useEffect, useRef } from "react";
import { getJson, type Health, type MeReply } from "./api/client";
import { CrashGuard } from "./components/CrashGuard";
import { Failure } from "./components/Failure";
import { Notice } from "./components/Notice";
import { SideNav } from "./components/SideNav";
import { HealthNotice, TopBar } from "./components/TopBar";
import { useAccount } from "./lib/account";
import { useRecoveries } from "./lib/health";
import { ADMIN_VIEWS, useRoute, type Route } from "./lib/route";
import { AskView } from "./views/AskView";
import { usePolling } from "./lib/usePolling";
import { CleanupView } from "./views/CleanupView";
import { LibraryView } from "./views/LibraryView";
import { LoginView } from "./views/LoginView";
import { SearchView } from "./views/SearchView";
import { SettingsView } from "./views/SettingsView";
import { StorageView } from "./views/StorageView";
import { UsersView } from "./views/UsersView";
import { ViewerView } from "./views/viewer/ViewerView";

export default function App() {
  const route = useRoute();
  const health = usePolling((signal) => getJson<Health>("/api/health", { signal }).then((r) => r.data), 5_000);
  const recoveries = useRecoveries(health); // after an outage the view loads again, as the notice promises
  const account = useAccount(recoveries); // who is signed in: asked first, and again after an outage
  const me = account.me;
  // Signing in is a page of its own; nowhere yet while the server has not said who is signed in.
  // A user, who searches and reads, starts in Ask when the address names no page. Shown as Ask at once, so arriving
  // there is the first page, not a move to another one; the address follows.
  const lands = me?.role === "user" && route.view === "library" && !window.location.hash.replace(/^#\/?/, "");
  const shown: Route = lands ? { view: "ask" } : route;
  useEffect(() => {
    if (lands) window.location.hash = "#/ask";
  }, [lands]);
  const where = me === undefined ? null : me === null ? "sign-in" : shown.view === "item" ? `item-${shown.id}` : shown.view;
  const main = useRef<HTMLElement>(null);
  useFocusOnArrival(main, where);
  return (
    <div className="flex min-h-screen flex-col">
      <TopBar health={health} me={me ?? null} onSignOut={account.signOut} />
      <div className="flex flex-1 flex-col lg:flex-row">
        {me && <SideNav admin={me.role === "admin"} current={shown.view === "item" ? "library" : shown.view} />}
        <main ref={main} key={recoveries} tabIndex={-1} className="min-w-0 flex-1 px-4 py-6 outline-none md:px-8 md:py-8">
          <HealthNotice health={health} />
          {me === undefined ? (
            account.error ? <Failure what="This page" error={account.error} /> : null
          ) : me === null ? (
            <LoginView onSignedIn={account.signedIn} />
          ) : (
            <CrashGuard key={where}>
              <View route={shown} me={me} health={health.data} />
            </CrashGuard>
          )}
        </main>
      </div>
    </div>
  );
}

const ADMIN_TITLES: Partial<Record<Route["view"], string>> = {
  storage: "Storage", cleanup: "Clean-up", users: "Users", settings: "Settings",
};

/** The view the address names, as the account signed in may see it. The server refuses a user an admin's view
 * anyway; here the page says so instead. */
function View({ route, me, health }: { route: Route; me: MeReply; health: Health | undefined }) {
  const admin = me.role === "admin";
  if (!admin && ADMIN_VIEWS.has(route.view)) {
    return (
      <div className="max-w-3xl">
        <h1 tabIndex={-1} className="mb-5 text-[22px] font-semibold tracking-tight">{ADMIN_TITLES[route.view]}</h1>
        <Notice title="Only an admin can open this page." />
      </div>
    );
  }
  switch (route.view) {
    case "ask":
      return <AskView />;
    case "storage":
      return <StorageView />;
    case "search":
      return <SearchView q={route.q} health={health} admin={admin} />;
    case "cleanup":
      return <CleanupView />;
    case "users":
      return <UsersView me={me} />;
    case "settings":
      return <SettingsView />;
    case "item":
      return <ViewerView key={route.id} id={route.id} t={route.t} page={route.page} compare={route.compare} admin={admin} />;
    default:
      return <LibraryView admin={admin} />;
  }
}

/** On moving to another view, puts the keyboard and screen readers on its heading, as a new page would. A view
 * whose heading arrives with its data, such as a recording, gets it a moment later. Not on the first load, which
 * comes once the server has said who is signed in (`where` is null until then). */
function useFocusOnArrival(main: React.RefObject<HTMLElement | null>, where: string | null) {
  const first = useRef(true);
  useEffect(() => {
    if (where === null) return;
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
