import { useState } from "react";
import { getJson, type PlaceTotals, type PlaceTreeReply, type SavingsReply, type ScanReply } from "../api/client";
import { Notice } from "../components/Notice";
import { announceChange } from "../lib/changes";
import { usePolling } from "../lib/usePolling";
import { DuplicateGroups } from "./storage/DuplicateGroups";
import { FolderMap } from "./storage/FolderMap";
import { ImportantFiles } from "./storage/ImportantFiles";
import { PlacesTable } from "./storage/PlacesTable";
import { SavingsPanel } from "./storage/SavingsPanel";
import { LastScan, ScanForm } from "./storage/ScanForm";

/** The scanned places: scan one, explore its folders and mark what is important, see the files marked important and
 * the identical files across places, and what clean-up saves. */
export function StorageView() {
  const places = usePolling((signal) => getJson<PlaceTotals[]>("/api/places", { signal }).then((r) => r.data), 0, false);
  const trees = usePolling((signal) => getJson<PlaceTreeReply[]>("/api/tree", { signal }).then((r) => r.data), 0, false);
  const savings = usePolling((signal) => getJson<SavingsReply>("/api/savings", { signal }).then((r) => r.data), 0, false);
  const [scanned, setScanned] = useState<ScanReply | null>(null);
  const [scans, setScans] = useState(0); // each scan shows the duplicates again from their first page

  function afterScan(reply: ScanReply) {
    setScanned(reply);
    setScans((n) => n + 1);
    places.reload();
    trees.reload();
    savings.reload();
    announceChange(); // the savings in the top bar too
  }

  function afterForget(name: string) {
    if (scanned?.place_name === name) setScanned(null); // its last-scan summary would name a place no longer known
    setScans((n) => n + 1);
    places.reload();
    trees.reload();
    savings.reload();
    announceChange(); // Search's places, Clean-up and Settings load again too
  }

  const roots = new Map((places.data ?? []).map((place) => [place.name, place.root]));
  const flagged = places.data?.find((place) => place.name === scanned?.place_name)?.flagged ?? [];
  return (
    <div className="max-w-5xl">
      <h1 tabIndex={-1} className="mb-5 text-[22px] font-semibold tracking-tight">Storage</h1>
      <Notice title="Scanning only reads files. Nothing is moved or deleted." />
      <ScanForm onScanned={afterScan} />
      {scanned && <LastScan reply={scanned} flagged={flagged} />}
      <FolderMap trees={trees.data} error={trees.error} preferredPlace={scanned?.place_name} onMarked={() => {
        trees.reload();
        announceChange(); // the important files and the clean-up proposals follow
      }} />
      <PlacesTable places={places.data} error={places.error} onForgotten={afterForget} />
      <ImportantFiles roots={roots} />
      <DuplicateGroups key={scans} roots={roots} />
      <SavingsPanel savings={savings.data} error={savings.error} />
    </div>
  );
}
