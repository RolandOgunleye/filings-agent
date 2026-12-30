import { useState } from "react";
import { sendFeedback } from "../api.ts";

type Props = {
  jobId: string;
  claim?: number;
  saved?: boolean; // the vote already stored, if any
  options: { label: string; helpful: boolean }[];
};

export function Vote({ jobId, claim, saved, options }: Props) {
  const [vote, setVote] = useState(saved);
  const [failed, setFailed] = useState(false);

  async function send(helpful: boolean) {
    const before = vote;
    setVote(helpful);
    setFailed(false);
    try {
      await sendFeedback(jobId, helpful, claim);
    } catch {
      setVote(before);
      setFailed(true);
    }
  }

  return (
    <>
      {options.map(({ label, helpful }) => (
        <button key={label} className="quiet" aria-pressed={vote === helpful} onClick={() => send(helpful)}>{label}</button>
      ))}
      <span role="status" className="muted">{failed ? "Not saved, try again" : vote !== undefined ? "Thanks, recorded" : ""}</span>
    </>
  );
}
