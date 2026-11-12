import { getJson, type Health, type LibraryItem } from "./api/client";
import { SideNav } from "./components/SideNav";
import { HealthNotice, TopBar } from "./components/TopBar";
import { useRoute } from "./lib/route";
import { usePolling } from "./lib/usePolling";

export default function App() {
  const route = useRoute();
  const health = usePolling((signal) => getJson<Health>("/api/health", { signal }).then((r) => r.data), 5_000);
  return (
    <div className="flex min-h-screen flex-col">
      <TopBar health={health} />
      <div className="flex flex-1 flex-col md:flex-row">
        <SideNav current={route.view === "storage" ? "storage" : "library"} />
        <main className="min-w-0 flex-1 px-4 py-6 md:px-10 md:py-8">
          <HealthNotice health={health} />
          {route.view === "storage" ? <StorageView /> : route.view === "item" ? <ItemView id={route.id} /> : <LibraryView />}
        </main>
      </div>
    </div>
  );
}

function Title({ children }: { children: string }) {
  return <h1 className="text-[22px] font-semibold tracking-tight">{children}</h1>;
}

function LibraryView() {
  const { data } = usePolling((signal) => getJson<LibraryItem[]>("/api/items?limit=1", { signal }), 10_000, false);
  const total = data?.total;
  return (
    <section className="max-w-3xl">
      <Title>Library</Title>
      {total === 0 && (
        <p className="mt-3 text-muted">Nothing here yet. Recordings and PDFs appear here once they are processed.</p>
      )}
      {!!total && <p className="mt-3 text-muted">{total} {total === 1 ? "file" : "files"} processed.</p>}
    </section>
  );
}

function ItemView({ id }: { id: number }) {
  return (
    <section className="max-w-3xl">
      <Title>{`File ${id}`}</Title>
    </section>
  );
}

function StorageView() {
  return (
    <section className="max-w-3xl">
      <Title>Storage</Title>
      <p className="mt-3 text-muted">Scanning only reads files. Nothing is moved or deleted.</p>
    </section>
  );
}
