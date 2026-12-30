import { useState } from "react";
import type { Job } from "../api.ts";
import { reportAsText, statusLabel } from "../format.ts";
import { ClaimItem } from "./ClaimItem.tsx";
import { Vote } from "./Vote.tsx";

function CopyButton({ text }: { text: string }) {
  const [label, setLabel] = useState("Copy with sources");
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setLabel("Copied");
    } catch {
      setLabel("Copy failed");
    }
    setTimeout(() => setLabel("Copy with sources"), 2000);
  }
  return <button className="quiet" onClick={copy}>{label}</button>;
}

export function Report({ job, jobId }: { job: Job; jobId: string }) {
  const { claims = [], evidence = [], errors = [], note } = job.result ?? {};
  const [filter, setFilter] = useState("");
  const statuses = [...new Set(claims.map((c) => c.status))];
  const verified = claims.filter((c) => c.status === "verified").length;

  return (
    <>
      {claims.length === 0 ? (
        <p>{note || "No verified answer was found. Try naming the company and the fiscal year."}</p>
      ) : (
        <>
          <div className="actions">
            <span>{verified} of {claims.length} claims verified</span>
            <CopyButton text={reportAsText(job)} />
          </div>
          {statuses.length > 1 && (
            <div className="actions" role="group" aria-label="Show claims">
              {["", ...statuses].map((s) => (
                <button key={s} className="quiet" aria-pressed={filter === s} onClick={() => setFilter(s)}>
                  {s ? statusLabel(s) : "All"} ({s ? claims.filter((c) => c.status === s).length : claims.length})
                </button>
              ))}
            </div>
          )}
          <ol className="claims">
            {claims.map((c, i) => (!filter || c.status === filter) && (
              <ClaimItem key={i} claim={c} index={i} evidence={evidence} jobId={jobId} saved={job.feedback?.[i]} />
            ))}
          </ol>
        </>
      )}
      <div className="actions">
        <span>Was this report useful?</span>
        <Vote jobId={jobId} saved={job.feedback?.report} options={[{ label: "Yes", helpful: true }, { label: "No", helpful: false }]} />
      </div>
      {errors.length > 0 && (
        <details className="notes">
          <summary>Research notes ({errors.length})</summary>
          <ul>{errors.map((e, i) => <li key={i}>{e}</li>)}</ul>
        </details>
      )}
    </>
  );
}
