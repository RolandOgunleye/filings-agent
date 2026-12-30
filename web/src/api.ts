export type Claim = { text: string; status: string; reason: string; source_ids: string[] };
export type Evidence = { source_id: string; text: string; url: string; company?: string | null }; // company = its official SEC name
export type Result = { claims?: Claim[]; evidence?: Evidence[]; errors?: string[]; note?: string };
export type Job = {
  status: "queued" | "running" | "done" | "failed";
  question: string;
  progress: string[];
  result?: Result;
  error?: string;
  feedback?: Record<string, boolean>; // "report" or a claim's position -> helpful
};

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  let r: Response;
  try {
    r = await fetch(url, options);
  } catch (e) {
    if (options?.signal?.aborted) throw e;
    throw new Error("The server could not be reached. Check your connection and try again.");
  }
  if (!r.ok) {
    const { detail } = await r.json().catch(() => ({}));
    throw new Error(typeof detail === "string" ? detail : `Request failed: ${r.status}`);
  }
  return r.status === 204 ? (undefined as T) : r.json();
}

export const ask = (question: string) =>
  request<{ job_id: string }>(`/research?question=${encodeURIComponent(question)}`, { method: "POST" });

export const getJob = (id: string, signal?: AbortSignal) => request<Job>(`/jobs/${encodeURIComponent(id)}`, { signal });

export const eventsUrl = (id: string) => `/jobs/${encodeURIComponent(id)}/events`;

/** claim = its position in the report; leave it out to rate the whole report. */
export const sendFeedback = (id: string, helpful: boolean, claim?: number) =>
  request<void>(`/jobs/${encodeURIComponent(id)}/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ helpful, claim }),
  });
