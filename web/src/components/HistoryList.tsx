import { Link } from "react-router";
import type { Entry } from "../history.ts";

const day = (iso: string) => new Date(iso).toLocaleDateString(undefined, { dateStyle: "medium" });

export function HistoryList({ entries }: { entries: Entry[] }) {
  return (
    <ul className="lines">
      {entries.map((e) => (
        <li key={e.id} className="entry">
          <Link to={`/report/${e.id}`}>{e.question}</Link>
          <time className="muted" dateTime={e.askedAt}>{day(e.askedAt)}</time>
        </li>
      ))}
    </ul>
  );
}
