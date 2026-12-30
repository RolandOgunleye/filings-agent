export function AboutPage() {
  return (
    <>
      <title>How it works - Filings Agent</title>
      <h1>How it works</h1>
      <p className="lead">The app reads companies' annual reports (10-K and 40-F) from the SEC and checks its own answers before showing them.</p>
      <h2>From question to report</h2>
      <ol>
        <li>Your question is split into smaller tasks, one per company and year.</li>
        <li>For each task, the app fetches passages from the filing and the financial data the company filed with it.</li>
        <li>An AI model writes the answer as separate claims, each citing its sources.</li>
        <li>Each claim is checked. Weak ones get one more round of research.</li>
      </ol>
      <h2>What each status means</h2>
      <dl>
        <dt className="status verified">Verified</dt>
        <dd>A number matches the company's filed financial data, or a second AI model found that the cited passage supports the text.</dd>
        <dt className="status partial">Partly supported</dt>
        <dd>The cited passage backs only some of the claim.</dd>
        <dt className="status unverified">Could not be verified</dt>
        <dd>There was nothing to check the claim against, or the check failed.</dd>
        <dt className="status mismatch">Contradicts the filing</dt>
        <dd>The number differs from the filed data. It stays in the report so you can see it.</dd>
      </dl>
      <p>Text with no support is removed and listed in the research notes.</p>
      <h2>Before you rely on an answer</h2>
      <p>Numbers are compared in code, but text is judged by an AI model, which can be wrong. Open the source under a claim and read the passage. This is research assistance, not investment advice.</p>
    </>
  );
}
