/** Talking to ffdrive's own server. The reply shapes come from the server's schema (schema.d.ts, generated with
 * `npm run types`), so a change on either side shows up as a type error. */
import type { components } from "./schema";

type Shapes = components["schemas"];
export type Health = Shapes["Health"];
export type SavingsReply = Shapes["SavingsReply"];
export type JobReply = Shapes["JobReply"];
export type LibraryItem = Shapes["DocumentItem"] | Shapes["RecordingItem"];
export type PlaceTotals = Shapes["PlaceTotals"];
export type PlaceKind = PlaceTotals["kind"];
export type PlaceTreeReply = Shapes["PlaceTreeReply"];
export type FolderNodeReply = Shapes["FolderNodeReply"];
export type FileLeafReply = Shapes["FileLeafReply"];
export type ContentKind = FolderNodeReply["items"][number]["kind"];
export type FlaggedFile = Shapes["FlaggedFile"];
export type ScanReply = Shapes["ScanReply"];
export type DuplicateGroupReply = Shapes["DuplicateGroupReply"];
export type SubclipReply = Shapes["SubclipReply"];
export type NearDuplicateReply = Shapes["NearDuplicateReply"];
export type RecordingItem = Shapes["RecordingItem"];
export type DocumentItem = Shapes["DocumentItem"]; // a file read page by page: a PDF, a deck, a document, a picture
export type RecordingDocument = Shapes["RecordingDocument"];
export type PdfDocument = Shapes["PdfDocument"]; // the pages of a file read page by page, or a deck's slides
export type Document = RecordingDocument | PdfDocument;
export type Section = Shapes["Section"];
export type RelatedReply = Shapes["RelatedReply"];
export type VersionDiffReply = Shapes["VersionDiffReply"];
export type SlideDiffReply = Shapes["SlideDiffReply"];
export type LogEntry = Shapes["LogEntry"];
export type AddReply = Shapes["AddReply"];
export type UploadReply = Shapes["UploadReply"];
export type BrowseEntryReply = Shapes["BrowseEntryReply"];
export type BrowseReply = Shapes["BrowseReply"];
export type PathInspectReply = Shapes["PathInspectReply"];
export type DeleteReply = Shapes["DeleteReply"];
export type ForgetReply = Shapes["ForgetReply"];
export type SearchReply = Shapes["SearchReply"];
export type SearchHit = Shapes["SearchHitReply"];
export type AskReply = Shapes["AskReply"];
export type QuestionTrace = Shapes["QuestionTrace"];
export type CleanupStatsReply = Shapes["CleanupStatsReply"];
export type MarkReply = Shapes["MarkReply"];
export type RefreshReply = Shapes["RefreshReply"];
export type ProposalsReply = Shapes["ProposalsReply"];
export type ChoiceReply = Shapes["ChoiceReply"];
export type DuplicateProposalsReply = Shapes["DuplicateProposalsReply"];
export type BinReply = Shapes["BinReply"];
export type BinEntryReply = Shapes["BinEntryReply"];
export type BinDays = Shapes["BinDays"];
export type MeReply = Shapes["MeReply"]; // who is signed in
export type Role = MeReply["role"];
export type UserReply = Shapes["UserReply"];
export type LoginBody = Shapes["LoginBody"];
export type NewUserBody = Shapes["NewUserBody"];
export type PasswordBody = Shapes["PasswordBody"];
export type VideoEngineChoice = Shapes["VideoEngineChoice"];
export type GingerOptions = Shapes["GingerOptions"];
export type PepperOptions = Shapes["PepperOptions"];
export type SaffronOptions = Shapes["SaffronOptions"];
export type VideoSettingsReply = Shapes["VideoSettingsReply"];
export type VideoSettingsBody = Shapes["VideoSettingsBody"];
export type OwnerNoticeReply = Shapes["OwnerNoticeReply"];
export type NoticeItemReply = Shapes["NoticeItemReply"];
export type LeaverTargetsReply = Shapes["LeaverTargetsReply"];
export type LeaverReportReply = Shapes["LeaverReportReply"];
export type LeaverProposeReply = Shapes["LeaverProposeReply"];
export type ImportantFileReply = Shapes["ImportantFileReply"];
export type MarkImportantReply = Shapes["MarkImportantReply"];
export type FilePreviewReply = Shapes["FilePreviewReply"];
export type CompressedReply = Shapes["CompressedReply"];
export type ExportPlanReply = Shapes["ExportPlanReply"];
export type ExportDocumentReply = Shapes["ExportDocumentReply"];
export type ExportReadReply = Shapes["ExportReadReply"];
export type ScenarioSavingReply = Shapes["ScenarioSavingReply"];
export type ComputeCostReply = Shapes["ComputeCostReply"];
export type SettingsReply = Shapes["SettingsReply"];
export type RulesReply = Shapes["RulesReply"];
export type RulesPreviewReply = Shapes["RulesPreviewReply"];
export type PlaceAccessReply = Shapes["PlaceAccessReply"];
export type PlaceAccessUpdatedReply = Shapes["PlaceAccessUpdatedReply"];
export type AccessLogReply = Shapes["AccessLogReply"];
export type ScheduleReply = Shapes["ScheduleReply"];
export type ExportSummaryReply = Shapes["ExportSummaryReply"];
export type PersonaOptionReply = Shapes["PersonaOptionReply"];
export type DemoPersonaReply = Shapes["DemoPersonaReply"];
export type GraphNodeReply = Shapes["GraphNodeReply"];
export type GraphEdgeReply = Shapes["GraphEdgeReply"];
export type RelationGraphReply = Shapes["RelationGraphReply"];
export type FileHitReply = Shapes["FileHitReply"];
export type FileHitsReply = Shapes["FileHitsReply"];
export type RelationsRunReply = Shapes["RelationsRunReply"];

/** A failed call: the HTTP status (0 when the server cannot be reached) and the server's own message. */
export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

export interface Reply<T> {
  data: T;
  total: number | null; // for a page of a long list, the whole list's length (X-Total-Count)
}

const UNREACHABLE = "cannot reach ffdrive's server; start it with `uv run ffdrive app`";
const SIGNED_OUT = "ffdrive:signed-out";
// Sent with every request. A page on another site, or on another port of this laptop, can make the browser send a form
// to ffdrive with the admin's cookie, but it cannot add a header of its own: the server refuses a change without it.
const OWN_PAGE = { "X-Ffdrive": "1" };

async function call(path: string, init: RequestInit & { headers?: Record<string, string> }): Promise<Response> {
  let reply: Response;
  try {
    reply = await fetch(path, { ...init, headers: { ...init.headers, ...OWN_PAGE } });
  } catch (error) {
    if (init.signal?.aborted) throw error; // cancelled on purpose: not a failure to show
    throw new ApiError(0, UNREACHABLE);
  }
  // 401: no one is signed in, such as after the session ended; the page goes back to signing in
  if (reply.status === 401 && !init.signal?.aborted) window.dispatchEvent(new Event(SIGNED_OUT));
  if (!reply.ok) throw new ApiError(reply.status, await failure(reply));
  return reply;
}

/** Calls `react` each time the server answers that no one is signed in. Returns the way to stop. */
export function onSignedOut(react: () => void): () => void {
  window.addEventListener(SIGNED_OUT, react);
  return () => window.removeEventListener(SIGNED_OUT, react);
}

async function failure(reply: Response): Promise<string> {
  try {
    const { detail } = await reply.json();
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) return detail.map((item) => item?.msg ?? String(item)).join("; ");
  } catch {
    // not JSON: fall through to the status
  }
  return `the server answered ${reply.status} ${reply.statusText}`.trim();
}

export async function getJson<T>(path: string, { signal }: { signal?: AbortSignal } = {}): Promise<Reply<T>> {
  const reply = await call(path, { signal });
  const total = reply.headers.get("X-Total-Count");
  return { data: (await reply.json()) as T, total: total === null ? null : Number(total) };
}

export async function sendJson<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
  { signal }: { signal?: AbortSignal } = {},
): Promise<T> {
  const json = body === undefined ? {} : { body: JSON.stringify(body), headers: { "Content-Type": "application/json" } };
  const reply = await call(path, { method, signal, ...json });
  if (reply.status === 204) return undefined as T; // done, with nothing to say: signing out, removing a user
  return (await reply.json()) as T;
}

/** Posts a form, such as files to upload, as it is. */
export async function sendForm<T>(path: string, form: FormData, { signal }: { signal?: AbortSignal } = {}): Promise<T> {
  const reply = await call(path, { method: "POST", body: form, signal });
  return (await reply.json()) as T;
}

/** A failure because the server or its database is down. The health notice already says how to start them. */
export function isOutage(error: unknown): boolean {
  return error instanceof ApiError && (error.status === 0 || error.status === 503);
}

/** What a part of a view says when it cannot load: one short line in an outage, else the server's message. */
export function failureText(what: string, error: unknown): string {
  return isOutage(error)
    ? `${what} cannot be shown until ffdrive's server and database run.`
    : `${what} cannot be shown: ${messageOf(error)}`;
}

/** What to show for a failure: the server's own message, or the error's. */
export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
