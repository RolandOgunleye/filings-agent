import { useState } from "react";
import { Link } from "react-router";
import { HistoryList } from "../components/HistoryList.tsx";
import { clearHistory, loadHistory } from "../history.ts";

export function HistoryPage() {
  const [entries, setEntries] = useState(loadHistory);
  const [search, setSearch] = useState("");
  const shown = entries.filter((e) => e.question.toLowerCase().includes(search.trim().toLowerCase()));

  function clear() {
    if (!confirm("Clear your question history in this browser?")) return;
    clearHistory();
    setEntries([]);
  }

  return (
    <>
      <title>History - Filings Agent</title>
      <h1>History</h1>
      <p className="lead">Your last 50 questions, stored only in this browser.</p>
      {entries.length === 0 ? (
        <p>You haven't asked anything yet. <Link to="/">Ask a question</Link></p>
      ) : (
        <>
          <label htmlFor="search">Search your questions</label>
          <div className="ask-row">
            <input id="search" type="search" value={search} onChange={(e) => setSearch(e.target.value)} />
            <button className="quiet" onClick={clear}>Clear history</button>
          </div>
          {shown.length ? <HistoryList entries={shown} /> : <p>No question matches.</p>}
        </>
      )}
    </>
  );
}
