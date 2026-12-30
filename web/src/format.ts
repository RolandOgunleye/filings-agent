import type { Evidence, Job } from "./api.ts";

const LABELS: Record<string, string> = {
  verified: "Verified",
  partial: "Partly supported",
  unverified: "Could not be verified",
  mismatch: "Contradicts the filing",
};
export const statusLabel = (status: string) => LABELS[status] ?? status;

/** Source ids are "xbrl:accession:metric:period end" or "accession:document:section:hash". */
export function sourceName(id: string): string {
  const part = id.split(":");
  if (part[0] === "xbrl") return `SEC financial data: ${part[2]?.replaceAll("_", " ")}, period ending ${part[3]}`;
  return `Annual filing: ${part[2] ?? "source"}`;
}

/** The evidence a claim cites, each once, skipping ids that were not fetched. */
export function citedSources(ids: string[], evidence: Evidence[]): Evidence[] {
  const byId = new Map(evidence.map((e) => [e.source_id, e]));
  return [...new Set(ids)].flatMap((id) => byId.get(id) ?? []);
}

/** The official SEC names behind a claim, so a reader can spot data from the wrong company. */
export const companyNames = (sources: Evidence[]) => [...new Set(sources.flatMap((s) => s.company ?? []))].join(", ");

export function reportAsText(job: Job): string {
  const claims = (job.result?.claims ?? []).map((c) => {
    const sources = citedSources(c.source_ids, job.result?.evidence ?? []);
    const company = companyNames(sources);
    return [`- [${statusLabel(c.status)}] ${c.text}`, ...(company ? [`  Company: ${company}`] : []),
      ...sources.map((s) => `  ${sourceName(s.source_id)}, ${s.url}`)].join("\n");
  });
  return [job.question, claims.join("\n"), "Research assistance, not investment advice."].join("\n\n");
}
