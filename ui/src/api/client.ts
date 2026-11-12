/** Talking to Slimstore's own server. The reply shapes come from the server's schema (schema.d.ts, generated with
 * `npm run types`), so a change on either side shows up as a type error. */
import type { components } from "./schema";

type Shapes = components["schemas"];
export type Health = Shapes["Health"];
export type SavingsReply = Shapes["SavingsReply"];
export type JobReply = Shapes["JobReply"];
export type LibraryItem = Shapes["PdfItem"] | Shapes["RecordingItem"];
export type PlaceTotals = Shapes["PlaceTotals"];
export type PlaceKind = PlaceTotals["kind"];
export type FlaggedFile = Shapes["FlaggedFile"];
export type ScanReply = Shapes["ScanReply"];
export type DuplicateGroupReply = Shapes["DuplicateGroupReply"];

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

const UNREACHABLE = "cannot reach Slimstore's server; start it with `uv run slimstore app`";

async function call(path: string, init: RequestInit): Promise<Response> {
  let reply: Response;
  try {
    reply = await fetch(path, init);
  } catch (error) {
    if (init.signal?.aborted) throw error; // cancelled on purpose: not a failure to show
    throw new ApiError(0, UNREACHABLE);
  }
  if (!reply.ok) throw new ApiError(reply.status, await failure(reply));
  return reply;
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
  return (await reply.json()) as T;
}

/** What to show for a failure: the server's own message, or the error's. */
export function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
