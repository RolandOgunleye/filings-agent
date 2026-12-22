# Verified Filings Research Agent

A research assistant that answers analyst-style questions about public companies using their official SEC filings, and checks every claim before showing it.

It breaks a question into sub-tasks, pulls filing sections and financial data through a custom MCP server, and writes a report in which every claim cites its sources. Each number is then compared **in code** against the company's XBRL data, and each sentence is checked against the passage it cites. Weak claims get one more round of research. Anything still unsupported is removed and reported as an error.

> Research assistance, not investment advice. It never says whether to buy or sell anything.

## Why

Reading filings takes hours, and general-purpose chatbots confidently make up numbers. This tool is faster than reading and safer than a chatbot because it proves its claims.

| Typical research agent | This project |
|---|---|
| Cites a web page somewhere near the claim | Cites the exact filing, year and section |
| Numbers come from the model's text | Every number is checked in code against XBRL |
| "Cited" is assumed to mean "supported" | A verifier checks each claim against its cited passage |

## Example

"How much did Apple's revenue grow in fiscal 2024?" returns three verified claims:

- FY2024 revenue was $391,035M, which matches XBRL.
- FY2023 revenue was $383,285M, which matches XBRL.
- Revenue grew 2.02%, computed from the two XBRL values.

Each claim is printed with its status (`verified`, `mismatch`, `unverified`…), the reason, and its source ids.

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

- **Planner** turns the question into structured sub-tasks (company, fiscal year, what to find).
- **Researchers** run in parallel. Each one calls MCP tools and records evidence with a source id. A failed tool call becomes an error, not a crash.
- **Synthesizer** writes claims. Claims that cite unknown sources are dropped.
- **Verifier** checks each claim. Growth figures are computed in plain Python, never by the model. Mismatches are kept as real contradictions. Unsupported, partial or unverified claims go back to the researchers once.

### MCP tools (`mcp_server/`)

| Tool | What it does |
|---|---|
| `resolve_company` | Ticker or name → SEC CIK |
| `get_passages` | Ranked passages from a 10-K's sections for a fiscal year |
| `get_fact` | The XBRL value of a metric as reported in that year's annual filing |
| `check_claim` | Compares a number quoted in a claim against XBRL |

Supported metrics include revenue, net income, operating income and operating cash flow, with both US-GAAP and IFRS concepts. The EDGAR client stays under the SEC's 10 requests/second limit and caches responses.

## Stack

- **Agents:** LangGraph
- **LLM:** local models through Ollama by default (`qwen3:4b` writes, `gemma3:4b` judges); Gemini (`google-genai`) optional
- **Tools:** custom MCP server (official `mcp` Python SDK, stdio)
- **Data:** SEC EDGAR filings and XBRL company facts
- **API:** FastAPI; job records in Postgres (`psycopg`), job queue in Redis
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

To run the API (needs Docker for Postgres and Redis), start the API and a worker in two terminals:

```bash
docker compose up -d
uvicorn app.main:app      # accepts questions, queues job ids in Redis
python -m app.worker      # pops job ids and runs the agent
```

The API only queues jobs, so nothing runs without a worker. Several workers can run at once: each claims a job by moving it into its own processing list (`BLMOVE`), and a restarted worker re-queues only the job it was running when it died. Give each worker a fixed `WORKER_ID` (the default is the hostname).

Open http://localhost:8000 to ask a question in the browser: it shows live progress, then each claim with its status, why it was verified, and links to the source filings.

`POST /research?question=...` returns a `job_id`. `GET /jobs/{id}` returns the job, and `GET /jobs/{id}/events` streams its progress over SSE. API docs: http://localhost:8000/docs.

To run everything in Docker instead (API, worker, Postgres, Redis; Ollama stays on the host for the GPU):

```bash
docker compose --profile app up -d --build
```

## Tests

```bash
pytest
```

### Evals

`evals/golden.json` holds questions with known answers. A case passes when every expected fact comes back as a verified claim about the right company; no-answer cases pass only if nothing is verified. An expected fact can name its own company (comparisons) or require `"growth": true` (the percentage itself must be verified). `"company": [""]` matches any company.

```bash
python -m evals.run                 # all cases, real LLM calls
python -m evals.run apple-growth    # one case
EVAL_RUNS=3 python -m evals.run     # each case 3 times; flags cases that pass only sometimes
```

CI runs `pytest` on every push and the evals weekly or on demand (Actions → evals → Run workflow), with Gemini. Add `GEMINI_API_KEY` and `SEC_USER_AGENT` as repository secrets.

## Layout

```
agents/graph.py             LangGraph agent: planner, researchers, synthesizer, verifier
mcp_server/server.py        MCP tools
mcp_server/edgar_client.py  rate-limited, cached EDGAR HTTP client
mcp_server/sections.py      filing index and 10-K section extraction
mcp_server/xbrl.py          XBRL fact lookup and claim checking
app/main.py                 FastAPI job API and SSE progress
app/store.py                job records in Postgres
app/worker.py               Redis queue worker that runs the agent
app/static/index.html       web page: ask, watch progress, read the checked claims
evals/                      golden set, scorer, runner
tests/                      pytest suite
```

## Roadmap

- [x] EDGAR MCP server with XBRL verification
- [x] LangGraph agent with a verify-and-retry loop
- [x] LangSmith tracing; survives the MCP server dying mid-run
- [x] FastAPI service with a job queue (`POST /research`, `GET /jobs/{id}`, streamed progress)
- [x] Postgres job store, Docker Compose
- [x] Redis job queue with a separate worker process
- [x] Golden-set evals in CI
- [x] Web UI
- [x] Several workers safely (per-worker processing lists), Postgres connection pool
- [x] Docker image for the API and worker
- [ ] Hosted deployment
