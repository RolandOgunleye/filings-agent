// Kept in this browser only: there are no accounts, and other people's questions are not listed.
export type Entry = { id: string; question: string; askedAt: string };
const KEY = "history";

export function loadHistory(): Entry[] {
  try {
    const list = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(list) ? list : [];
  } catch {
    return [];
  }
}

function save(list: Entry[]) {
  try {
    localStorage.setItem(KEY, JSON.stringify(list));
  } catch {
    // storage is off or full: the report still works, it is just not listed
  }
}

export const addToHistory = (id: string, question: string) =>
  save([{ id, question, askedAt: new Date().toISOString() }, ...loadHistory()].slice(0, 50));
export const clearHistory = () => save([]);
