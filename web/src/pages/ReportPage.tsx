import { Link, useParams } from "react-router";
import { Report } from "../components/Report.tsx";
import { useJob } from "../useJob.ts";

export function ReportPage() {
  const { id = "" } = useParams();
  const { job, progress, error } = useJob(id);
  const finished = job?.status === "done" || job?.status === "failed";
  const steps = progress.length ? progress : ["waiting to start"];

  return (
    <>
      <title>{job ? `${job.question} - Filings Agent` : "Report - Filings Agent"}</title>
      <h1 className="question">{job?.question ?? (error ? "Report unavailable" : "Loading report")}</h1>
      {error && <p className="error" role="alert">{error}</p>}
      {job && !finished && !error && (
        <>
          <ol className="progress" aria-live="polite">{steps.map((s, i) => <li key={i}>{s}</li>)}</ol>
          <p className="muted">This can take a few minutes. You can leave and come back to this page.</p>
        </>
      )}
      {job?.status === "failed" && <p className="error" role="alert">This question could not be answered: {job.error}</p>}
      {job?.status === "done" && <Report job={job} jobId={id} />}
      {(finished || error) && <p className="again"><Link to="/">Ask another question</Link></p>}
    </>
  );
}
