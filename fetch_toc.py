"""
Latest-issue tables of contents for the leading rheumatology journals.

Deterministic, like fetch_pubmed.py: PubMed's own volume/issue fields decide
which issue is the latest, and every title, author and abstract is copied
verbatim. No AI touches any of it. Writes docs/data/toc.json, which the
viewer loads only when someone opens "Seneste numre".

A table of contents is the whole issue, so nothing is filtered out here --
editorials, letters and corrections included -- the opposite of
fetch_pubmed._parse_article, which keeps the library to evidence.
"""

import json
import re
import statistics
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

import fetch_pubmed as fp

# ISO abbreviation (what PubMed's [ta] field and the library's `journal` use)
# and the full name shown on the page. Only journals that publish real issues
# can be here: PubMed records no issue at all for Semin Arthritis Rheum, and
# Arthritis Res Ther files a whole year as issue 1 -- neither has a "latest
# issue" to show. J Rheumatol and Scand J Rheumatol both work if wanted.
TOC_JOURNALS = [
    ("Ann Rheum Dis", "Annals of the Rheumatic Diseases"),
    ("Arthritis Rheumatol", "Arthritis & Rheumatology"),
    ("Lancet Rheumatol", "The Lancet Rheumatology"),
    ("Nat Rev Rheumatol", "Nature Reviews Rheumatology"),
    ("Rheumatology (Oxford)", "Rheumatology"),
    ("Arthritis Care Res (Hoboken)", "Arthritis Care & Research"),
    ("RMD Open", "RMD Open"),
]

# How far around today to look for issues. Ahead as well as back: a January
# issue printed in December carries a January date.
WINDOW_BACK_DAYS = 200
WINDOW_AHEAD_DAYS = 120

# An issue PubMed is still filling in is skipped for the previous one.
# Rheumatology (Oxford) 65(12) showed 13 records against 52-79 for the issues
# before it on 2026-12-07 -- a table of contents with four fifths missing. The
# newest issue is used once it holds at least this share of the median of the
# (up to) three issues before it.
PARTIAL_FRACTION = 0.5

# A plain issue number, or a combined one like "11-12". Supplements ("Suppl 2")
# are left out: they are conference abstracts, not the journal's latest issue,
# and J Rheumatol's sorted above its real December issue.
ISSUE_NUMBER = re.compile(r"^(\d+)(?:\s*-\s*\d+)?$")

# Section keys stored in the data; the viewer relabels them in Danish
# (TOC_SECTION_LABEL in docs/index.html), as it does for evidence types.
SECTION_ORDER = ["Editorial", "Guideline", "Review", "Article", "Correspondence", "Correction"]
CORRECTION_TYPES = {"Published Erratum", "Retraction of Publication",
                    "Retraction Notice", "Expression of Concern"}
GUIDELINE_TYPES = {"Guideline", "Practice Guideline", "Consensus Development Conference"}
REVIEW_TYPES = {"Review", "Systematic Review", "Meta-Analysis"}
# Classified, then left out of toc.json (owner, 2026-12-08): leaders, letters
# and errata aren't what the view is for. The issue's count leaves them out too.
DROPPED_SECTIONS = {"Editorial", "Correspondence", "Correction"}

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def classify_section(publication_types, title: str) -> str:
    """
    Where an article sits in the table of contents, from PubMed's own type.

    The title is read first: a "Comment on: ..." / "Response to ..." title is
    a letter whatever it is tagged. Rheumatology (Oxford) files its comment
    letters as Comment + Editorial, and some as plain "Journal Article"; no
    real editorial opens that way. After that, Editorial comes before
    Comment, because an editorial on a paper in the same issue is usually
    tagged both and is still the issue's editorial.
    """
    types = set(publication_types)
    if types & CORRECTION_TYPES:
        return "Correction"
    if fp.COMMENT_TITLE.search(title or ""):
        return "Correspondence"
    if "Editorial" in types:
        return "Editorial"
    if types & {"Letter", "Comment"}:
        return "Correspondence"
    if types & GUIDELINE_TYPES:
        return "Guideline"
    if types & REVIEW_TYPES:
        return "Review"
    # Not "research": plain "Journal Article" also covers The Lancet
    # Rheumatology's comments and profiles and Nat Rev Rheumatol's research
    # highlights, so the section is named for what PubMed knows, no more.
    return "Article"


def _issue_key(volume: str, issue: str):
    """Sortable (volume, issue), or None for anything that isn't a plain issue."""
    m = ISSUE_NUMBER.match((issue or "").strip())
    if not m or not (volume or "").strip().isdigit():
        return None
    return int(volume), int(m.group(1))


def pick_latest_issue(counts: dict):
    """
    counts: {(volume, issue): records in the window}. Returns the newest issue
    that isn't still being filled in (see PARTIAL_FRACTION), plus the issues
    passed over on the way, newest first.
    """
    ordered = sorted(counts, key=lambda vi: _issue_key(*vi), reverse=True)
    skipped = []
    for i, vi in enumerate(ordered):
        before = [counts[o] for o in ordered[i + 1:i + 4]]
        if not before or counts[vi] >= PARTIAL_FRACTION * statistics.median(before):
            return vi, skipped
        skipped.append(vi)
    return None, skipped


def _esummary_issues(session, pmids: list) -> dict:
    """PMID -> (volume, issue), for the plain-numbered issues among them."""
    out = {}
    for i in range(0, len(pmids), 200):
        resp = fp._get(session, "esummary.fcgi",
                       {"db": "pubmed", "id": ",".join(pmids[i:i + 200]), "retmode": "json"},
                       timeout=60)
        time.sleep(fp.REQUEST_DELAY)
        result = resp.json().get("result", {})
        for pmid in result.get("uids", []):
            doc = result.get(pmid, {})
            vol, iss = doc.get("volume", ""), doc.get("issue", "")
            if _issue_key(vol, iss):
                out[pmid] = (vol.strip(), iss.strip())
    return out


def latest_issue(session, iso: str, today: datetime):
    """(volume, issue, skipped) for the journal's latest complete-enough issue."""
    resp = fp._get(session, "esearch.fcgi", {
        "db": "pubmed",
        "term": f'"{iso}"[ta]',
        "retmax": 2000,
        "retmode": "json",
        "datetype": "pdat",
        "mindate": (today - timedelta(days=WINDOW_BACK_DAYS)).strftime("%Y/%m/%d"),
        "maxdate": (today + timedelta(days=WINDOW_AHEAD_DAYS)).strftime("%Y/%m/%d"),
    }, timeout=30)
    time.sleep(fp.REQUEST_DELAY)
    pmids = resp.json().get("esearchresult", {}).get("idlist", [])
    counts = {}
    for vi in _esummary_issues(session, pmids).values():
        counts[vi] = counts.get(vi, 0) + 1
    if not counts:
        return None, None, []
    picked, skipped = pick_latest_issue(counts)
    if picked is None:
        return None, None, skipped
    return picked[0], picked[1], skipped


def _sort_number(text: str):
    """The first number in a page range or article number: "e133-e134" -> 133."""
    m = re.search(r"\d+", text or "")
    return int(m.group()) if m else None


def _pages(article: ET.Element):
    """
    What a reader would cite: the page range, or for an online-only journal the
    article number (RMD Open's e007412). Rheumatology (Oxford) has neither --
    its pii is an internal id, not a position in the issue -- so None.
    """
    pgn = fp._text(article.find(".//Pagination/MedlinePgn"))
    if pgn:
        return pgn
    for el in article.findall("ELocationID"):
        value = fp._text(el)
        if el.get("EIdType") == "pii" and value and re.fullmatch(r"e\d+", value):
            return value
    return None


def _pub_month(article: ET.Element):
    """The issue's cover date as "YYYY-MM", or None if PubMed doesn't give a month."""
    pd = article.find(".//Journal/JournalIssue/PubDate")
    if pd is None:
        return None
    year = fp._text(pd.find("Year"))
    month = (fp._text(pd.find("Month")) or "").strip().lower()
    if not year:
        medline = fp._text(pd.find("MedlineDate")) or ""
        m = re.match(r"(\d{4})\s+([A-Za-z]{3})", medline)
        if not m:
            return None
        year, month = m.group(1), m.group(2).lower()
    num = int(month) if month.isdigit() else MONTHS.get(month[:3])
    return f"{year}-{num:02d}" if num else None


def parse_toc_article(pubmed_article: ET.Element, iso: str):
    """One table-of-contents entry, copied verbatim. None if it isn't this journal's."""
    article = pubmed_article.find(".//Article")
    if article is None:
        return None
    if (fp._text(article.find(".//Journal/ISOAbbreviation")) or "") != iso:
        return None
    pmid = fp._text(pubmed_article.find(".//PMID"))
    title = fp._text(article.find("ArticleTitle"))
    if not (pmid and title):
        return None
    pub_types = sorted({t for t in (fp._text(p) for p in
                        article.findall(".//PublicationTypeList/PublicationType")) if t})
    last_names = [n for n in (fp._text(a.find("LastName"))
                  for a in article.findall(".//AuthorList/Author")) if n]
    return {
        "pmid": pmid,
        "title": title,
        "first_author": last_names[0] if last_names else "",
        "last_author": last_names[-1] if last_names else "",
        "pages": _pages(article),
        "publication_types": pub_types,
        "section": classify_section(pub_types, title),
        "abstract_sections": fp._parse_abstract(article),
        "_month": _pub_month(article),
    }


def fetch_issue(session, iso: str, volume: str, issue: str) -> list:
    """Every article PubMed files under this journal, volume and issue."""
    resp = fp._get(session, "esearch.fcgi", {
        "db": "pubmed",
        "term": f'"{iso}"[ta] AND "{volume}"[vi] AND "{issue}"[ip]',
        "retmax": 1000,
        "retmode": "json",
    }, timeout=30)
    time.sleep(fp.REQUEST_DELAY)
    pmids = resp.json().get("esearchresult", {}).get("idlist", [])
    articles = []
    for i in range(0, len(pmids), 200):
        root = fp._efetch(session, pmids[i:i + 200])
        time.sleep(fp.REQUEST_DELAY)
        for pa in root.findall(".//PubmedArticle"):
            rec = parse_toc_article(pa, iso)
            # No abstract, no entry (owner, 2026-12-08): research highlights,
            # short comments and letters. Guidelines are exempt, as in the
            # library (fetch_pubmed): societies often publish them without one.
            if rec and rec["section"] not in DROPPED_SECTIONS and (
                    rec["abstract_sections"] or rec["section"] == "Guideline"):
                articles.append(rec)

    # Section order first, then the order the journal printed them in. Without
    # a page or article number, PMID order is the nearest stand-in: PubMed
    # numbers records roughly in the order it receives them.
    def key(a):
        n = _sort_number(a["pages"])
        return (SECTION_ORDER.index(a["section"]), n is None, n or 0, int(a["pmid"]))
    articles.sort(key=key)
    return articles


def update_toc(toc_path: str, today: datetime = None) -> dict:
    """
    Refresh every journal's latest-issue table of contents. A journal that
    fails (PubMed down, no issue found) keeps the entry it had, so one bad
    fetch never blanks a table of contents that was fine last week.
    Returns {journal: "85(11), 30 artikler" | error text} for the run report.
    """
    if today is None:
        today = datetime.now()
    path = Path(toc_path)
    previous = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            previous = {j["journal"]: j for j in json.load(f).get("journals", [])}

    session = fp._session()
    journals, report = [], {}
    for iso, name in TOC_JOURNALS:
        try:
            volume, issue, skipped = latest_issue(session, iso, today)
            if volume is None:
                raise RuntimeError("intet nummer fundet i PubMed")
            articles = fetch_issue(session, iso, volume, issue)
            if not articles:
                raise RuntimeError(f"{volume}({issue}) gav ingen artikler")
        except Exception as exc:  # one journal must not sink the rest
            if iso in previous:
                journals.append(previous[iso])
            report[iso] = f"FEJL ({exc}); beholdt {'forrige' if iso in previous else 'intet'}"
            continue
        months = [a.pop("_month") for a in articles]
        # The month most of the issue carries -- its cover date. Not the
        # latest: RMD Open fills one issue over a quarter, article by article.
        dated = [m for m in months if m]
        month = max(set(dated), key=dated.count) if dated else None
        journals.append({
            "journal": iso,
            "name": name,
            "volume": volume,
            "issue": issue,
            "month": month,
            "count": len(articles),
            "articles": articles,
        })
        note = f"{volume}({issue}), {len(articles)} artikler"
        if skipped:
            note += " -- sprang over " + ", ".join(f"{v}({i})" for v, i in skipped) + " (under indeksering)"
        report[iso] = note

    payload = {"generated_at": today.strftime("%Y-%m-%d"), "journals": journals}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    return report


if __name__ == "__main__":
    for journal, note in update_toc("docs/data/toc.json").items():
        print(f"{journal}: {note}")
