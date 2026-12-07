"""
update_library.py

Takes raw PubMed search hits (list of dicts, one per article) and:
- classifies into disease groups (most specific match wins; a second group only
  for a genuine overlap, e.g. large-vessel vasculitis under both Vasculitis
  and PMR/GCA)
- dedups against existing data/library.json by PMID
- prepends new records (newest first)
- drops records >24 months old
- stamps first_seen on new records, and strips any leftover time_bucket
- writes data/library.json as {"generated_at": "YYYY-MM-DD", "records": [...]}

Also exposes days_since_last_run(), which is how the weekly run decides how
far back to search: a missed week has to be fetched by the next one or it is
never fetched at all.

Usage: import this module and call update_library(new_hits, library_path)
new_hits: list of dicts with keys:
    pmid, journal, first_author, last_author, date (YYYY-MM-DD),
    title, abstract_sections (list of {label, text}), keywords (list of str),
    evidence_type, tier (int 1-4), raw_text (title + abstract, used only for classification)
"""

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

# Order matters: more specific groups checked before General
DISEASE_PATTERNS = [
    # First in the list because it is the most specific entry in it and the
    # most easily stolen: IgG4-RD is defined by the organs it infiltrates, so
    # its papers routinely name another disease in passing ("mimicking
    # Sjögren", "IgG4-related aortitis", "ANCA-negative"), and whichever
    # pattern below ran first would claim them. Nothing is lost the other way
    # round -- this pattern requires the disease's own vocabulary, never the
    # bare isotype, so an "IgG4 monoclonal antibody" trial in RA still falls
    # through to RA (see the query's own note in fetch_pubmed.py).
    ("IgG4-RD", r"igg-?4[- ]related|\bIgG-?4-RD\b|immunoglobulin g-?4[- ]related|"
                r"mikulicz|riedel'?s? thyroiditis|k[uü]ttner tumou?r|"
                r"type 1 autoimmune pancreatitis|retroperitoneal fibrosis|"
                r"ormond'?s? disease"),
    # JIA sits under RA (owner, 2026-12-07); full names only, as in the query.
    ("RA", r"rheumatoid arthritis|juvenile idiopathic arthritis|juvenile (?:chronic )?arthritis"),
    ("PsA/SpA", r"psoriatic arthritis|spondyloarthritis|ankylosing spondylitis"),
    ("SLE", r"systemic lupus erythematosus|\blupus\b"),
    ("IIM", r"myositis|dermatomyositis|inclusion body myositis|antisynthetase"),
    # PMR/GCA is checked before Vasculitis: giant cell arteritis matches both,
    # and it belongs with polymyalgia rheumatica.
    ("PMR/GCA", r"polymyalgia rheumatica|giant cell arteritis|temporal arteritis|"
                r"\bGCA\b|\bPMR\b"),
    ("Vasculitis", r"vasculitis|\bANCA\b|\bGPA\b|\bEGPA\b|"
                   r"eosinophilic granulomatosis|takayasu|IgA vasculitis|"
                   r"henoch-schonlein|cryoglobulin|small vessel vasculitis|"
                   # Behçet under Vasculitis (owner, 2026-12-07).
                   r"beh[cç]et"),
    ("Sjögren", r"sj[oö]gren"),
    ("SSc", r"systemic sclerosis|scleroderma"),
    ("Crystal", r"\bgout\b|\bgouty\b|calcium pyrophosphate|\bCPPD\b|pseudogout|"
                r"monosodium urate|crystal arthropathy|crystal arthritis"),
    # Bare acronyms need disambiguation: \bTRAPS\b alone also matches the plain
    # word "traps" (e.g. "extracellular traps" in NET biology, PMID 42598105),
    # and \bCAPS\b is ambiguous even within rheumatology -- Cryopyrin-Associated
    # Periodic Syndrome vs. Catastrophic Antiphospholipid Syndrome (both real,
    # completely different diseases; PMID 42559394 used the latter). This is
    # the fallback classifier only -- AI's disease_groups normally wins -- but
    # the same collision applies here, so require the disambiguating context.
    # The TRAPS branch is anchored with ^: an unanchored (?!.*extracellular
    # traps) lets re.search retry from later positions in the text and defeats
    # the exclusion the moment "traps" appears again anywhere after the
    # disqualifying phrase (common -- the phrase is usually only spelled out
    # once, then just "traps"/"NETs" afterward). Anchoring forces the whole
    # check to run once, against the full text, from position zero.
    ("Autoinflammatory", r"VEXAS|autoinflammatory disease|familial mediterranean fever|"
                          r"adult-onset still|cryopyrin-associated periodic syndrome|"
                          r"^(?=.*\bTRAPS\b)(?!.*extracellular traps)|"
                          r"cryopyrin.{0,30}\bCAPS\b|\bCAPS\b.{0,30}cryopyrin"),
    ("General", r"rheumatic disease|inflammatory rheumatic|"
                r"rheumatology.*(vaccin|pregnan|comorbid)"),
]

TIME_WINDOW_DAYS = 24 * 30  # ~24 months retention

# A record may belong to more than one group, but only where it genuinely
# covers both. The one case the fallback classifier can recognise on its own:
# large-vessel vasculitis papers treat GCA and Takayasu together, so they
# belong under Vasculitis and PMR/GCA alike.
#
# Matched against the TITLE only, deliberately. Against the abstract it also
# fires on Takayasu-only papers and on incidental mentions in unrelated case
# reports; in the title it means the paper is actually about LVV as a whole.
LVV_OVERLAP = re.compile(r"large[- ]vessel vasculitis", re.IGNORECASE)


def classify_disease_groups(raw_text: str, title: str = None) -> list:
    """
    Return every disease group the text belongs to, most specific first, or an
    empty list if none match. Normally one group; two only for a genuine
    overlap (see LVV_OVERLAP).
    """
    text = raw_text.lower()
    groups = []
    for group, pattern in DISEASE_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            groups.append(group)
            break

    if LVV_OVERLAP.search(title if title is not None else raw_text):
        for group in ("Vasculitis", "PMR/GCA"):
            if group not in groups:
                groups.append(group)

    return groups


def load_library(path: Path) -> list:
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    # The file was a bare list of records before generated_at was added;
    # accept either shape so an old library.json still loads.
    if isinstance(data, list):
        return data
    return data.get("records", [])


def days_since_last_run(library_path: str, today: datetime = None,
                        minimum: int = 7) -> int:
    """
    How many days the next PubMed sweep has to cover, from `generated_at`.

    The window used to be a fixed 7 days, which silently assumed that last
    week's run reached the library. On 2026-11-09 it hadn't: the 2026-11-02 run
    searched, classified, committed and pushed 135 records, and then its pull
    request sat unmerged, so `library.json` was still a week behind and nobody
    saw an error anywhere. A 7-day window would have skipped that week for
    good, and ROUTINE.md is explicit about why that is the one unrecoverable
    failure -- a mistyped record gets corrected downstream, a record that was
    never fetched is invisible to every later correction.

    So the window is derived rather than assumed: the gap since the run that
    actually produced the current file, plus a day of overlap, and never less
    than `minimum`. Re-fetching is free -- update_library dedups by PMID -- so
    the only cost of a too-wide window is classifying records that are already
    in the library.

    A record recovered this way is stamped with the run that fetched it, not
    the run that missed it; first_seen means "when this library first saw it",
    and backfilling it to look otherwise would park it permanently behind
    every reader's "seen" marker.
    """
    today = today or datetime.now()
    path = Path(library_path)
    if not path.exists():
        return minimum
    generated_at = json.loads(path.read_text(encoding="utf-8")).get("generated_at")
    if not generated_at:
        return minimum
    try:
        last_run = datetime.strptime(generated_at, "%Y-%m-%d")
    except ValueError:
        return minimum
    return max(minimum, (today - last_run).days + 1)


# Records ruled out of the library for good, with why and when: the AI step's
# `exclude` label (translational research) and the 2026-12-07 clean-up. Kept
# beside library.json as the audit trail of what was dropped; the viewer
# never reads it.
EXCLUDED_FILE = "excluded.json"


def load_excluded(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_excluded(path: Path, log: dict) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(dict(sorted(log.items())), f, ensure_ascii=False, indent=2)


def update_library(new_hits: list, library_path: str, today: datetime = None) -> dict:
    """
    Returns: {"added": int, "total": int, "by_group": {group: count},
              "excluded": [{"pmid", "title", "reason"}]}

    A hit carrying `exclude` (a short Danish reason) is not added. The AI step
    sets it on human translational research -- mechanistic laboratory work whose
    endpoint is biology, not diagnosis, prognosis or treatment -- which the
    owner ruled out on 2026-12-07; animal work is already dropped in code
    (fetch_pubmed.is_animal_study). Every exclusion comes back in "excluded"
    so the digest can list it: a record dropped without a trace would be the
    one failure nothing downstream can see.
    """
    if today is None:
        today = datetime.now()

    path = Path(library_path)
    library = load_library(path)
    existing_pmids = {rec["pmid"] for rec in library}
    # Once excluded, always excluded: the late-indexed path re-finds old records
    # whenever PubMed indexes them, so without this a translational paper ruled
    # out one week would be back the next.
    excluded_path = path.with_name(EXCLUDED_FILE)
    excluded_log = load_excluded(excluded_path)
    existing_pmids |= excluded_log.keys()

    added = 0
    excluded = []
    for hit in new_hits:
        if hit["pmid"] in existing_pmids:
            continue  # dedup
        if hit.get("exclude"):
            excluded.append({"pmid": hit["pmid"], "title": hit["title"], "reason": hit["exclude"]})
            excluded_log[hit["pmid"]] = {"title": hit["title"], "reason": hit["exclude"],
                                         "date": today.strftime("%Y-%m-%d")}
            existing_pmids.add(hit["pmid"])
            continue

        # Prefer AI-assigned groups (labels, not a content change) if given;
        # fall back to regex only when the hit wasn't pre-classified. Accepts
        # either a disease_groups list or a single legacy disease_group.
        groups = hit.get("disease_groups")
        if not groups:
            single = hit.get("disease_group")
            groups = [single] if single else classify_disease_groups(
                hit.get("raw_text", hit["title"]), hit["title"]
            )
        if not groups:
            continue  # doesn't match any group, skip

        record = {
            "pmid": hit["pmid"],
            "languages": hit.get("languages", []),
            "publication_types": hit.get("publication_types", []),
            "disease_groups": groups,
            "evidence_type": hit["evidence_type"],
            "tier": hit["tier"],
            "journal": hit["journal"],
            "first_author": hit["first_author"],
            "last_author": hit["last_author"],
            "date": hit["date"],
            "title": hit["title"],
            "abstract_sections": hit["abstract_sections"],
            "keywords": hit.get("keywords", []),
            "first_seen": today.strftime("%Y-%m-%d"),
        }
        # Set only when AI's weekly read flags something a deterministic
        # filter didn't catch (see ROUTINE.md) -- a short reason, shown on
        # the card and countable in the header banner. Omitted entirely
        # otherwise, not set to None, so it stays falsy in the viewer's JS.
        if hit.get("flagged"):
            record["flagged"] = hit["flagged"]
            # A flag says "look at this"; suggest_remove says the weekly read
            # judged the record unfit outright -- off-topic, a name collision,
            # a comorbidity-only mention, not evidence at all. The viewer
            # arrives at the flag queue with those cards' "Fjern" box already
            # ticked. Meaningless without a flag, so it is only carried with
            # one, and like flagged it is omitted rather than set to False.
            if hit.get("suggest_remove"):
                record["suggest_remove"] = True
        library.insert(0, record)  # prepend, newest first
        existing_pmids.add(hit["pmid"])
        added += 1

    # Drop records older than retention window
    cutoff = today - timedelta(days=TIME_WINDOW_DAYS)
    library = [
        rec for rec in library
        if datetime.strptime(rec["date"], "%Y-%m-%d") >= cutoff
    ]

    # EXCLUDE_TYPES is applied at fetch time, so a type added to that set only
    # ever kept *future* records out -- anything already stored stayed. Applied
    # here as well, the next run clears them out: three trial protocols typed
    # as RCT and one retraction notice, as of 2026-11.
    from fetch_pubmed import EXCLUDE_TYPES
    library = [
        rec for rec in library
        if not (set(rec.get("publication_types") or []) & EXCLUDE_TYPES)
    ]

    # first_seen is when a record entered this library, which is not its
    # publication date: one weekly sweep returns articles dated weeks apart,
    # so a date range can't answer "what is new since I last looked". Records
    # from before the field existed are backfilled with their publication
    # date -- the closest honest guess -- and keep it from then on.
    # time_bucket used to be recomputed here and was read by nothing; it is
    # dropped from any record still carrying it.
    run_date = today.strftime("%Y-%m-%d")
    for rec in library:
        # Clamped to the run date for the same reason monthKey() clamps in the
        # viewer: journals post-date issues, so a record can carry a date
        # weeks ahead of the run that fetched it. Unclamped, those records
        # would sit permanently ahead of every "seen" marker and read as new
        # for ever.
        rec.setdefault("first_seen", min(rec["date"], run_date))
        rec.pop("time_bucket", None)

    # Sort: newest first overall (view logic re-groups by disease/type/bucket)
    library.sort(key=lambda r: r["date"], reverse=True)

    # generated_at is this run's date -- what the viewer shows as
    # "Sidst opdateret". Deliberately not the newest record's publication
    # date: journals post-date issues, so that would sit in the future.
    payload = {
        "generated_at": today.strftime("%Y-%m-%d"),
        "records": library,
    }

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    if excluded:
        save_excluded(excluded_path, excluded_log)

    # A cross-listed record counts once per group it appears under, so these
    # sum to more than `total` -- that's the tab counts, not a record count.
    by_group = {}
    for rec in library:
        for group in rec["disease_groups"]:
            by_group[group] = by_group.get(group, 0) + 1

    return {"added": added, "total": len(library), "by_group": by_group, "excluded": excluded}


def refresh_pending_types(library_path: str) -> dict:
    """
    Re-check PubMed for records that still carry no decisive PublicationType.

    Ahead-of-print records reach us before PubMed has indexed them, so their
    evidence_type is whatever the finding query guessed. PubMed assigns the real
    type weeks later, but nothing would revisit it -- update_library only ever
    touches new PMIDs. Run this each week to let those records settle.

    Returns: {"pending": int, "resolved": int, "retyped": int, "changes": {...}}
    """
    from fetch_pubmed import (fetch_publication_types, has_decisive_type,
                              classify_evidence_type)

    path = Path(library_path)
    with open(path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    records = payload if isinstance(payload, list) else payload.get("records", [])

    pending = [r for r in records
               if not has_decisive_type(r.get("publication_types", []))]
    if not pending:
        return {"pending": 0, "resolved": 0, "retyped": 0, "changes": {}}

    fetched = fetch_publication_types([r["pmid"] for r in pending])

    resolved = 0
    changes = {}
    for rec in pending:
        types = fetched.get(rec["pmid"])
        if not types or not has_decisive_type(types):
            continue  # PubMed still hasn't indexed it; try again next week
        rec["publication_types"] = types
        resolved += 1
        new_type = classify_evidence_type(types, rec["evidence_type"])
        if new_type != rec["evidence_type"]:
            key = f"{rec['evidence_type']} -> {new_type}"
            changes[key] = changes.get(key, 0) + 1
            rec["evidence_type"] = new_type

    if isinstance(payload, list):
        payload = {"generated_at": datetime.now().strftime("%Y-%m-%d"), "records": records}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    return {"pending": len(pending), "resolved": resolved,
            "retyped": sum(changes.values()), "changes": changes}


if __name__ == "__main__":
    print("update_library.py loaded. Import update_library() and call it with your hits.")
