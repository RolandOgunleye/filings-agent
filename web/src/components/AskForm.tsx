import { useState, type FormEvent } from "react";
import { useNavigate } from "react-router";
import { ask } from "../api.ts";
import { addToHistory } from "../history.ts";

const EXAMPLES = [
  "How much did Apple's revenue grow in fiscal 2024?",
  "Compare Apple's and Microsoft's revenue in fiscal 2024.",
  "What supply chain risks does Apple describe in its fiscal 2024 annual report?",
];

export function AskForm() {
  const navigate = useNavigate();
  const [question, setQuestion] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");

  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || sending) return;
    setQuestion(text);
    setSending(true);
    setError("");
    try {
      const { job_id } = await ask(trimmed);
      addToHistory(job_id, trimmed);
      navigate(`/report/${job_id}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setSending(false);
    }
  }

  return (
    <>
      <form onSubmit={(e: FormEvent) => { e.preventDefault(); send(question); }}>
        <label htmlFor="question">Your question</label>
        <div className="ask-row">
          <input id="question" required maxLength={1000} autoComplete="off" placeholder="Name a company and a fiscal year"
            value={question} onChange={(e) => setQuestion(e.target.value)} />
          <button className="primary" disabled={sending}>{sending ? "Sending" : "Ask"}</button>
        </div>
        {error && <p className="error" role="alert">{error}</p>}
      </form>
      <section>
        <h2>Try an example</h2>
        <ul className="lines">
          {EXAMPLES.map((e) => (
            <li key={e}><button className="link" disabled={sending} onClick={() => send(e)}>{e}</button></li>
          ))}
        </ul>
      </section>
    </>
  );
}
