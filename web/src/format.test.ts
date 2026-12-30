import assert from "node:assert/strict";
import test from "node:test";
import { citedSources, companyNames, reportAsText, sourceName } from "./format.ts";

const passage = { source_id: "0000320193-24-000123:aapl.htm:Item 1A:b7a9", text: "t", url: "https://sec.gov/a" };

test("source ids become readable names", () => {
  assert.equal(sourceName("xbrl:0000320193-24-000123:net_income:2024-09-28"), "SEC financial data: net income, period ending 2024-09-28");
  assert.equal(sourceName(passage.source_id), "Annual filing: Item 1A");
});

test("repeated and unknown citations are dropped", () => {
  assert.deepEqual(citedSources([passage.source_id, "gone", passage.source_id], [passage]), [passage]);
});

test("a claim names the SEC company behind it once, and older reports without one still work", () => {
  const alphabet = { ...passage, company: "Alphabet Inc." };
  assert.equal(companyNames([alphabet, { ...alphabet, source_id: "x" }, passage]), "Alphabet Inc.");
  assert.equal(companyNames([passage]), "");
});

test("copied report keeps each claim's status and link", () => {
  const text = reportAsText({ status: "done", question: "Q?", progress: [],
    result: { claims: [{ text: "C", status: "mismatch", reason: "", source_ids: [passage.source_id] }], evidence: [passage] } });
  assert.equal(text, "Q?\n\n- [Contradicts the filing] C\n  Annual filing: Item 1A, https://sec.gov/a\n\nResearch assistance, not investment advice.");
});
