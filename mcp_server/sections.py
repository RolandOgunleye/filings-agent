"""Find a company's annual filing (10-K or 40-F) and split it into citable passages."""
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import date
from html.parser import HTMLParser

from mcp_server.edgar_client import EdgarClient

ARCHIVES = "https://www.sec.gov/Archives/edgar/data"
SUBMISSIONS = "https://data.sec.gov/submissions"
STUB_MAX = 800  # a real section is longer than a pointer sentence
STUB_RE = re.compile(r"incorporated\s+(herein\s+)?by\s+reference|not\s+applicable", re.I)
ITEM_RE = re.compile(r"^\s*item\s+(\d{1,2}[a-c]?)\b\s*[.:\-–—]?", re.I | re.M)
PAGE_NOISE = re.compile(r"^(\d{1,3}|table of contents|page)$", re.I)

ITEMS_10K = {
    "1": "Business", "1A": "Risk Factors", "1B": "Unresolved Staff Comments", "1C": "Cybersecurity",
    "2": "Properties", "3": "Legal Proceedings", "4": "Mine Safety Disclosures",
    "5": "Market for Registrant's Common Equity", "6": "Reserved",
    "7": "Management's Discussion and Analysis", "7A": "Quantitative and Qualitative Disclosures About Market Risk",
    "8": "Financial Statements and Supplementary Data", "9": "Changes in and Disagreements with Accountants",
    "9A": "Controls and Procedures", "9B": "Other Information", "9C": "Foreign Jurisdictions that Prevent Inspections",
    "10": "Directors, Executive Officers and Corporate Governance", "11": "Executive Compensation",
    "12": "Security Ownership", "13": "Certain Relationships and Related Transactions",
    "14": "Principal Accountant Fees and Services", "15": "Exhibits and Financial Statement Schedules",
    "16": "Form 10-K Summary",
}

# Headings Canadian annual reports (AIF under Form 51-102F2, MD&A, statements) use in 40-F filings
SECTIONS_40F = [
    "Corporate Structure", "General Development of the Business", "Description of the Business",
    "Risk Factors", "Dividends", "Dividend History", "Description of Capital Structure", "Market for Securities",
    "Directors and Officers", "Directors and Executive Officers", "Legal Proceedings and Regulatory Actions",
    "Interest of Management and Others in Material Transactions", "Transfer Agents and Registrars",
    "Material Contracts", "Interests of Experts", "Audit Committee Information", "Audit Committee",
    "Additional Information", "Management's Discussion and Analysis",
    "Audited Annual Financial Statements", "Consolidated Financial Statements",
]

# Where proxy statements put Part III content; companies don't reuse the 10-K item titles
PROXY_HEADINGS = {
    "10": r"(election of )?directors|corporate governance",
    "11": r"executive compensation|compensation discussion and analysis",
    "12": r"security ownership|beneficial owners",
    "13": r"related (party|person)|transactions with related",
    "14": r"fees paid to|audit fees|principal account",
}


@dataclass
class Filing:
    cik: int
    form: str
    accession: str
    report_date: str
    filing_date: str
    url: str


@dataclass
class Passage:
    id: str
    section: str
    text: str
    form: str
    accession: str
    url: str


# ---------- HTML ----------

def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")  # older EDGAR HTML is Windows-1252


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "h5", "h6", "table"}
    SKIP = {"script", "style", "ix:header"}  # ix:header holds hidden inline-XBRL facts

    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")
        elif tag == "td":
            self.out.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(html: bytes | str) -> str:
    p = _Text()
    p.feed(_decode(html) if isinstance(html, bytes) else html)
    text = "".join(p.out).replace("\xa0", " ")
    lines = (re.sub(r"[ \t]+", " ", ln).strip() for ln in text.split("\n"))
    return "\n".join(ln for ln in lines if ln)


class _IndexTable(HTMLParser):
    """Rows of a filing's -index.htm page: Seq, Description, Document(link), Type, Size."""

    def __init__(self):
        super().__init__()
        self.rows, self.row, self.cell, self.href = [], None, None, None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.row, self.href = [], None
        elif tag == "td" and self.row is not None:
            self.cell = []
        elif tag == "a" and self.cell is not None and self.href is None:
            self.href = dict(attrs).get("href")

    def handle_endtag(self, tag):
        if tag == "td" and self.cell is not None:
            self.row.append("".join(self.cell).strip())
            self.cell = None
        elif tag == "tr" and self.row is not None:
            if len(self.row) >= 4 and self.href:
                self.rows.append({"description": self.row[1], "type": self.row[3],
                                  "url": "https://www.sec.gov" + self.href.removeprefix("/ix?doc=")})
            self.row = None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def parse_index(html: bytes | str) -> list[dict]:
    p = _IndexTable()
    p.feed(_decode(html) if isinstance(html, bytes) else html)
    return p.rows


# ---------- EDGAR lookups ----------

async def _json(client: EdgarClient, url: str) -> dict:
    return json.loads(await client.get(url))


def _rows(cols: dict):
    keys = ("form", "accessionNumber", "reportDate", "filingDate", "primaryDocument")
    for i in range(len(cols["form"])):
        yield {k: cols[k][i] for k in keys}


async def _filing_rows(client: EdgarClient, cik: int):
    """Recent filings first (newest first), then older pages only if the caller keeps iterating."""
    sub = await _json(client, f"{SUBMISSIONS}/CIK{cik:010d}.json")
    for r in _rows(sub["filings"]["recent"]):
        yield r
    for f in sub["filings"].get("files", []):
        for r in _rows(await _json(client, f"{SUBMISSIONS}/{f['name']}")):
            yield r


def _filing(cik: int, r: dict) -> Filing:
    acc = r["accessionNumber"]
    return Filing(cik, r["form"], acc, r["reportDate"], r["filingDate"],
                  f"{ARCHIVES}/{cik}/{acc.replace('-', '')}/{r['primaryDocument']}")


# shortcut: a reorganised company gets a new CIK and the SEC data doesn't link the old one; add others as they turn up
PREDECESSOR = {2115436: 34088}  # ExxonMobil Holdings Corp (July 2026) <- Exxon Mobil Corp


async def find_annual(client: EdgarClient, cik: int, fiscal_year: int) -> Filing:
    # shortcut: fiscal year = calendar year of the period end; FYs ending in Jan (retailers) land a year late
    amended = None
    async for r in _filing_rows(client, cik):
        if r["reportDate"][:4] != str(fiscal_year):
            continue
        if r["form"] in ("10-K", "40-F"):
            return _filing(cik, r)
        if r["form"] in ("10-K/A", "40-F/A") and amended is None:
            amended = r
    if amended:
        return _filing(cik, amended)
    if cik in PREDECESSOR:
        return await find_annual(client, PREDECESSOR[cik], fiscal_year)
    raise LookupError(f"No 10-K or 40-F for CIK {cik} fiscal year {fiscal_year}")


async def find_proxy(client: EdgarClient, annual: Filing) -> Filing | None:
    """First DEF 14A filed within ~200 days after the annual report (Part III is usually there)."""
    start = date.fromisoformat(annual.filing_date)
    best = None
    async for r in _filing_rows(client, annual.cik):
        d = date.fromisoformat(r["filingDate"])
        if d < start:
            break  # rows are newest first; everything after is older
        if r["form"] == "DEF 14A" and (d - start).days <= 200 and (best is None or r["filingDate"] < best["filingDate"]):
            best = r
    return _filing(annual.cik, best) if best else None


async def exhibits(client: EdgarClient, f: Filing) -> list[dict]:
    acc = f.accession
    return parse_index(await client.get(f"{ARCHIVES}/{f.cik}/{acc.replace('-', '')}/{acc}-index.htm"))


# ---------- sections ----------

def split_10k(text: str) -> dict[str, str]:
    """Item -> body. The table of contents also lists every item, so keep the occurrence with the longest body."""
    ms = [m for m in ITEM_RE.finditer(text) if m.group(1).upper() in ITEMS_10K]
    best: dict[str, str] = {}
    for i, m in enumerate(ms):
        body = text[m.end(): ms[i + 1].start() if i + 1 < len(ms) else len(text)].strip()
        item = m.group(1).upper()
        if len(body) > len(best.get(item, "")):
            best[item] = body
    return best


def _norm(line: str) -> str:
    return re.sub(r"\s+", " ", line.replace("’", "'")).strip().lower()


def split_headings(text: str, headings: list[str]) -> dict[str, str]:
    """Heading -> body, splitting on lines that equal a known heading; longest occurrence wins (skips the TOC)."""
    want = {_norm(h): h for h in headings}
    lines = text.split("\n")
    hits = [(i, want[_norm(ln)]) for i, ln in enumerate(lines) if _norm(ln) in want]
    best: dict[str, str] = {}
    for k, (i, name) in enumerate(hits):
        body = "\n".join(lines[i + 1: hits[k + 1][0] if k + 1 < len(hits) else len(lines)]).strip()
        if len(body) > len(best.get(name, "")):
            best[name] = body
    return best


def is_stub(body: str) -> bool:
    return len(body) <= STUB_MAX and bool(STUB_RE.search(body))


def stub_target(body: str) -> str | None:
    """'proxy', 'EX-13', or None (not applicable / unknown pointer)."""
    t = body.lower()
    if "reference" not in t:
        return None  # "Not applicable": nothing to follow
    if "proxy" in t:
        return "proxy"
    if "exhibit 13" in t or "annual report to" in t:
        return "EX-13"
    return None


def extract_proxy(text: str, item: str) -> str | None:
    """Body under the proxy heading for a Part III item, or None if the proxy has no such heading."""
    pat = PROXY_HEADINGS.get(item)
    if not pat:
        return None
    lines = text.split("\n")
    head = re.compile(rf"^({pat})\b", re.I)
    others = re.compile(rf"^({'|'.join(v for k, v in PROXY_HEADINGS.items() if k != item)})\b", re.I)
    best = ""
    for i, ln in enumerate(lines):
        if len(ln) < 90 and head.match(ln):
            j = next((j for j in range(i + 1, len(lines)) if len(lines[j]) < 90 and others.match(lines[j])), len(lines))
            body = "\n".join(lines[i + 1: j]).strip()
            if len(body) > len(best):
                best = body
    # shortcut: 30k chars bounds a heading that runs on to the end; refine with more proxy headings if answers need it
    return best[:30000] or None


def passages(body: str, section: str, src: Filing, url: str) -> list[Passage]:
    """Source id = accession:document:section:hash(text) - stable if splitting changes, unique across filings."""
    out, seen = [], {}
    doc = url.rsplit("/", 1)[-1]
    for para in body.split("\n"):
        para = para.strip()
        if not para or PAGE_NOISE.match(para):
            continue
        h = hashlib.sha256(" ".join(para.lower().split()).encode()).hexdigest()[:12]
        n = seen[h] = seen.get(h, 0) + 1
        pid = f"{src.accession}:{doc}:{section}:{h}" + (f"-{n}" if n > 1 else "")
        out.append(Passage(pid, section, para, src.form, src.accession, url))
    return out


async def _follow_stub(client: EdgarClient, annual: Filing, item: str, body: str) -> tuple[Filing, str, str] | None:
    """One hop only: the target is never followed again even if it is itself a stub."""
    target = stub_target(body)
    if target == "proxy":
        proxy = await find_proxy(client, annual)
        if proxy:
            found = extract_proxy(html_to_text(await client.get(proxy.url)), item)
            if found:
                return proxy, proxy.url, found
    elif target == "EX-13":
        ex = next((e for e in await exhibits(client, annual) if e["type"].upper().startswith("EX-13")), None)
        if ex:
            text = html_to_text(await client.get(ex["url"]))
            return annual, ex["url"], split_headings(text, [ITEMS_10K[item]]).get(ITEMS_10K[item]) or text
    return None


async def get_sections(client: EdgarClient, cik: int, fiscal_year: int,
                       wanted: set[str] | None = None) -> dict:
    """{'filing': Filing, 'passages': [Passage]}. `wanted` = 10-K item numbers or 40-F heading words."""
    f = await find_annual(client, cik, fiscal_year)
    out: list[Passage] = []
    if f.form.startswith("40-F"):
        # the annual report sits in the main document and/or EX-99 exhibits
        docs = [(f.url, "")] + [(e["url"], e["type"]) for e in await exhibits(client, f)
                                if e["type"].upper().startswith("EX-99")]
        for url, ex_type in docs:
            text = html_to_text(await client.get(url))
            secs = split_headings(text, SECTIONS_40F) or ({ex_type: text} if ex_type else {})
            for name, body in secs.items():
                if wanted is None or any(w.lower() in name.lower() for w in wanted):
                    out += passages(body, name, f, url)
    else:
        for item, body in split_10k(html_to_text(await client.get(f.url))).items():
            if wanted is not None and item not in {w.upper() for w in wanted}:
                continue
            src, url = f, f.url
            if is_stub(body) and (hit := await _follow_stub(client, f, item, body)):
                src, url, body = hit
            out += passages(body, f"Item {item}", src, url)
    return {"filing": asdict(f), "passages": [asdict(p) for p in out]}
