import type { Claim, Evidence } from "../api.ts";
import { citedSources, companyNames, sourceName, statusLabel } from "../format.ts";
import { Vote } from "./Vote.tsx";

type Props = { claim: Claim; index: number; evidence: Evidence[]; jobId: string; saved?: boolean };

export function ClaimItem({ claim, index, evidence, jobId, saved }: Props) {
  const sources = citedSources(claim.source_ids, evidence);
  const company = companyNames(sources);
  return (
    <li>
      <p className={`status ${claim.status}`}>{statusLabel(claim.status)}</p>
      <p className="claim-text">{claim.text}</p>
      {company && <p className="muted">Company: {company}</p>}
      {claim.reason && <p className="muted">{claim.reason}</p>}
      {sources.map((s) => (
        <details key={s.source_id} className="source">
          <summary>{sourceName(s.source_id)}</summary>
          <blockquote tabIndex={0}>{s.text}</blockquote>
          <a href={s.url} target="_blank" rel="noopener">Open the filing on sec.gov</a>
        </details>
      ))}
      <div className="actions">
        <Vote jobId={jobId} claim={index} saved={saved} options={[{ label: "This claim is wrong", helpful: false }]} />
      </div>
    </li>
  );
}
