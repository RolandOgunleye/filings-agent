import { Link } from "react-router";
import { AskForm } from "../components/AskForm.tsx";
import { HistoryList } from "../components/HistoryList.tsx";
import { loadHistory } from "../history.ts";

export function HomePage() {
  const recent = loadHistory().slice(0, 5);
  return (
    <>
      <title>Filings Agent</title>
      <h1>Ask about a company's annual filings</h1>
      <p className="lead">Every claim in the answer is checked against the filing it came from.</p>
      <AskForm />
      {recent.length > 0 && (
        <section>
          <h2>Your recent questions</h2>
          <HistoryList entries={recent} />
          <p><Link to="/history">See all</Link></p>
        </section>
      )}
    </>
  );
}
