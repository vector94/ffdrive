import { useEffect, useRef, useState } from "react";
import { getJson, type JobReply } from "../api/client";
import { announceChange } from "../lib/changes";
import { usePolling } from "../lib/usePolling";
import { AddFiles } from "./library/AddFiles";
import { ItemsTable } from "./library/ItemsTable";
import { JobsPanel } from "./library/JobsPanel";

/** The processed files: add more, follow them while they are processed, then open or delete each. A user only lists
 * and opens them: adding, processing and deleting are an admin's. */
export function LibraryView({ admin }: { admin: boolean }) {
  return (
    <div className="max-w-6xl">
      <h1 tabIndex={-1} className="text-[22px] font-semibold tracking-tight">Library</h1>
      {admin && <Processing />}
      <ItemsTable admin={admin} />
    </div>
  );
}

/** Adding files, and following them while they are processed. */
function Processing() {
  const [following, setFollowing] = useState(false);
  const jobs = usePolling((signal) => getJson<JobReply[]>("/api/jobs", { signal }).then((r) => r.data), 1_000, following);
  const busy = jobs.data?.some((job) => job.status === "waiting" || job.status === "working") ?? false;
  useEffect(() => setFollowing(busy), [busy]); // every second while files are processed, then stop
  const finished = jobs.data?.filter((job) => job.status === "done" || job.status === "failed").length ?? 0;
  const seen = useRef<number | null>(null);
  useEffect(() => {
    if (seen.current !== null && finished > seen.current) announceChange(); // the list and the totals catch up
    seen.current = finished;
  }, [finished]);
  return (
    <>
      <AddFiles onQueued={jobs.reload} />
      <JobsPanel jobs={jobs.data ?? []} />
    </>
  );
}
