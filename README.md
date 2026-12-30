# Filings Agent

Ask a question about a public company and get an answer from its annual report to the SEC. Every claim links to the passage or figure it came from and shows whether it passed a check.

![Asking how much Adobe's revenue grew. The model says 10.3%, the check calculates 10.8% and marks the claim as not verified, then a source passage is opened.](docs/demo.gif)

The wait is cut from this recording. The question took 110 seconds on a laptop.

For "How much did Apple's revenue grow in fiscal 2024?" it returns:

- FY2024 revenue was $391,035M (matches the SEC data)
- FY2023 revenue was $383,285M (matches the SEC data)
- Revenue grew 2.02% (calculated from those two figures)

It covers 10-K and 40-F annual reports, not quarterly ones. It is a research tool and doesn't give investment advice.

## Why the numbers are checked in code

An earlier version only checked a number in code if the model had labelled it, for example as revenue. Unlabelled claims went to a second model to judge. In testing that model approved "Intel's revenue in fiscal 2023 was $254.3 billion." The real figure is $54.2 billion.

Now company totals such as revenue and net income, and their growth, are compared in code, labelled or not, with the XBRL data the company filed. Any other number has to appear in the cited passage before the model is asked about it.

Companies had a similar problem. Asked about a company that doesn't exist, the agent picked a real one and reported its figures as verified. It now has to confirm which company the question means, and it reports nothing if it can't.

## Results

I test it with 30 questions that have known answers, using two small models that run on a laptop (`qwen3:4b` and `gemma3:4b`).

| Version | Passed | Median time |
|---|---|---|
| Before the company and number checks (Dec 27, 2026) | 23 of 30 | 52 s |
| After (Dec 30, 2026) | 30 of 30 | 56 s |

Each score is from one run. I used these same questions to find and fix the problems above, so expect a lower score on new ones. Some questions are slow: Walmart's revenue took 11 minutes and Pfizer's 15, because the models wrote far more text than they needed to.

## How it works

```
question
   │
   ▼
Planner ──(no sub-tasks)──► "need more detail"
   │ sub-tasks
   ▼
Researchers (parallel) ──MCP──► EDGAR MCP server ──► SEC EDGAR
   │ evidence + source ids
   ▼
Synthesizer ──► claims, each citing source ids
   │
   ▼
Verifier ──► numbers vs XBRL (in code), text vs cited passage
   │   └─ weak claims: re-research once
   ▼
report + errors          (every run traced in LangSmith)
```

- **Planner:** splits the question into sub-tasks, each with a company, a fiscal year and what to look for.
- **Researchers:** run in parallel and collect evidence through MCP tools. If a tool call fails, the error goes in the report and the run continues.
- **Synthesizer:** writes the claims. A claim that cites a source the researchers didn't find is dropped.
- **Verifier:** checks each claim. Weak claims get one more round of research. After that, unsupported claims are removed and listed as errors. Claims it couldn't fully confirm stay in the report, labelled `partial`, `unverified` or `mismatch`.

### MCP tools (`mcp_server/`)

| Tool | What it does |
|---|---|
| `resolve_company` | Ticker or name → SEC CIK |
| `confirm_company` | Checks that the company found is the one in the question, by its SEC name or by how often that year's filing uses the name ("Google" for Alphabet) |
| `get_passages` | Ranked passages from the 10-K or 40-F for a fiscal year |
| `get_fact` | The XBRL value of a metric as reported in that year's annual filing |
| `check_claim` | Compares a number quoted in a claim against XBRL |

It can check revenue, net income, operating income, operating cash flow, total assets, total liabilities and cash, under US-GAAP or IFRS. The EDGAR client stays under the SEC's 10 requests/second limit and caches responses.

## Stack

- **Agents:** LangGraph
- **LLM:** local models through Ollama by default (`qwen3:4b` writes, `gemma3:4b` judges); Gemini (`google-genai`) optional
- **Tools:** custom MCP server (official `mcp` Python SDK, stdio)
- **Data:** SEC EDGAR filings and XBRL company facts
- **API:** FastAPI; job records in Postgres (`psycopg`), job queue in Redis
- **Web app:** React, TypeScript, Vite
- **Observability:** LangSmith
- **Tests:** pytest

## Setup

Requires Python 3.11+.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows Git Bash: source .venv/Scripts/activate
pip install -e . pytest
cp .env.example .env             # then fill in the values
```

For the default local models, install [Ollama](https://ollama.com) and pull them (about 6 GB; runs on a 6 GB GPU):

```bash
ollama pull qwen3:4b && ollama pull gemma3:4b
```

| Variable | Required | Notes |
|---|---|---|
| `SEC_USER_AGENT` | yes | `"AppName you@example.com"`. The SEC returns 403 without it |
| `LLM_PROVIDER` | no | `ollama` (default) or `gemini` |
| `GEMINI_API_KEY` | with Gemini | Free key from Google AI Studio (20 requests/day on the writer model) |
| `WRITER_MODEL`, `JUDGE_MODEL`, `OLLAMA_URL` | no | Override the models or the Ollama address |
| `LLM_FALLBACK` | no | Second provider (`gemini` or `ollama`) used when the first fails. After 5 failures in a minute the first is skipped until they age out |
| `DAILY_JOBS_PER_CLIENT`, `DAILY_JOBS` | no | Question limits per IP address and in total (20 and 200 a day) |
| `JOB_TIMEOUT` | no | Seconds before a running job is failed (900) |
| `EDGAR_CACHE` | no | Path of the SEC response cache (`edgar_cache.sqlite` in the current folder) |
| `DATABASE_URL` | no | Defaults to the Compose Postgres, `postgresql://filings:filings@localhost:55432/filings` |
| `REDIS_URL` | no | Defaults to the Compose Redis, `redis://localhost:6379` |
| `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT` | no | Turns on tracing |

## Usage

```bash
set -a; . ./.env; set +a
python -m agents.graph "How much did Apple's revenue grow in fiscal 2024?"
```

The agent starts the MCP server itself as a child process. To run the server on its own, for example to connect it to another MCP client:

```bash
python -m mcp_server.server
```

It is also installed as a command, so any MCP client can use it without the rest of the project:

```bash
pip install git+https://github.com/RolandOgunleye/filings-agent
```

```json
{"mcpServers": {"sec-filings": {"command": "filings-mcp", "env": {"SEC_USER_AGENT": "AppName you@example.com"}}}}
```

Build the web app once (needs Node 22; the API serves the result):

```bash
cd web && npm ci && npm run build
```

For live reload while editing it, run `npm run dev` in `web/` next to the API.

To run the API (needs Docker for Postgres and Redis), start the API and a worker in two terminals:

```bash
docker compose up -d
uvicorn app.main:app      # accepts questions, queues job ids in Redis
python -m app.worker      # pops job ids and runs the agent
```

The API only queues jobs, so nothing runs without a worker. Several workers can run at once: each claims a job by moving it into its own processing list (`BLMOVE`), and a restarted worker re-queues only the job it was running when it died. Give each worker a fixed `WORKER_ID` (the default is the hostname). Workers share one SEC rate limit through Redis, and a job that takes its worker down twice is marked failed.

Open http://localhost:8000 to ask a question in the browser: it shows live progress, then each claim with its status, the reason, and links to the source filings. Open a source to read the exact passage behind a claim. Each question has its own link, so a refresh reopens the report. The History page lists your questions, which are kept only in your browser.

`POST /research?question=...` returns a `job_id`. `GET /jobs/{id}` returns the job, and `GET /jobs/{id}/events` streams its progress over SSE.

| Endpoint | What it does |
|---|---|
| `POST /jobs/{id}/feedback` | `{"claim": 0, "helpful": false}` flags one claim; leave `claim` out to rate the whole report |
| `GET /stats` | Job counts, p50/p95 latency, tokens used, helpful votes |
| `GET /healthz`, `GET /readyz` | The process is up; Postgres and Redis answer |

An empty question, or one over 1,000 characters, gets a 400, and a caller over the daily limit gets a 429. If Postgres or Redis is down, the API answers 503 and recovers by itself. API docs: http://localhost:8000/docs.

To run everything in Docker instead (API, worker, Postgres, Redis; Ollama stays on the host for the GPU):

```bash
docker compose --profile app up -d --build
```

## Deploy

`render.yaml` describes the API, worker, Postgres and Redis for [Render](https://render.com): **New → Blueprint**, pick the repo, then enter `GEMINI_API_KEY` and `SEC_USER_AGENT`. The worker needs a paid plan. There is no sign-in: anyone with the link can ask questions, up to the daily limits set in that file.

## Tests

```bash
pytest
cd web && npm test
```

`tests/test_integration.py` uses the real Postgres and Redis from `docker compose up -d` and is skipped when they aren't running. CI always runs it.

### Evals

`evals/golden.json` has 30 questions with known answers. A case passes when every expected fact comes back as a verified claim about the right company. Some questions have no answer, such as one about a made-up company, and those pass only if nothing is verified.

Options for an expected fact:

- `"company"`: which company it is about, for comparisons. `[""]` matches any company.
- `"growth": true`: the percentage itself must be verified.
- `"value"`: the figure the claim must state.
- `"mentions"`: a verified text claim must contain one of these words.

```bash
python -m evals.run                 # all cases, real LLM calls
python -m evals.run apple-growth    # one case
EVAL_RUNS=3 python -m evals.run     # each case 3 times; flags cases that pass only sometimes
```

CI runs `pytest` on every push and six of the evals weekly or on demand (Actions → evals → Run workflow), with Gemini. Add `GEMINI_API_KEY` and `SEC_USER_AGENT` as repository secrets.

## Layout

```
agents/graph.py             LangGraph agent: planner, researchers, synthesizer, verifier
mcp_server/server.py        MCP tools
mcp_server/edgar_client.py  rate-limited, cached EDGAR HTTP client
mcp_server/sections.py      filing index and 10-K section extraction
mcp_server/xbrl.py          XBRL fact lookup and claim checking
app/main.py                 FastAPI job API and SSE progress
app/store.py                job records in Postgres
render.yaml                 hosted deployment on Render
app/worker.py               Redis queue worker that runs the agent
web/                        React app: ask, watch progress, read the checked claims
evals/                      golden set, scorer, runner
tests/                      pytest suite
```
