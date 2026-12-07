"""
fetch_pubmed.py

Deterministic PubMed fetcher. Runs all 60 queries (12 disease groups x 5 evidence
types) against NCBI E-utilities over a recent date window (by Entrez date), parses the
XML, and returns hits as plain dicts. Title, authors, dates, journal, keywords,
and the structured abstract are extracted verbatim -- nothing here paraphrases
or edits fetched content. Preprints, errata/retractions, and anything not in
English or Danish are discarded.

disease_group is deliberately NOT set here -- that's the AI labeling step
(see ROUTINE.md Step 1). update_library.py falls back to its own regex
classifier if a hit reaches it unlabeled.

Usage: import this module and call fetch_all_hits()
"""

import os
import re
import time
from datetime import datetime, timedelta
from xml.etree import ElementTree as ET

import requests

EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"

# NCBI asks for a contact email for scripts hitting their API at scale / on a
# schedule, so they can reach you if something misbehaves instead of just
# blocking your IP. Set via env var (not hardcoded) so it never ends up in a
# public repo. Fine to leave unset for occasional manual/test runs.
CONTACT_EMAIL = os.environ.get("PUBMED_CONTACT_EMAIL", "")
TOOL_NAME = "reuma-evidens-digest"

# An NCBI API key raises the per-IP rate limit from 3 to 10 requests/sec. Free
# from the "API Key Management" panel of an NCBI account; set via env var like
# the contact address, so it stays out of the repo. Optional -- unset, the
# routine runs at the lower limit, which is what it has always done.
API_KEY = os.environ.get("PUBMED_API_KEY", "")

# Nominally 3 req/sec without a key, 10 with one, with a little headroom: the
# limiter counts per IP and this routine shares its egress address with
# whatever else the container is doing, so pacing exactly at the published
# limit leaves no room for anyone else's traffic.
REQUEST_DELAY = 0.12 if API_KEY else 0.40

# NCBI answers a tripped rate limit with 429 rather than queueing, and the
# 2026-10-12 run died on query 2 of 60 that way, losing the whole sweep. The
# limit is a short burst window, so a few seconds of backoff clears it --
# cheaper than pacing the other 59 queries slowly enough to never risk it, and
# unlike a bigger delay it also covers the 5xx and dropped connections that a
# 60-query run meets occasionally.
MAX_ATTEMPTS = 6
BACKOFF_START = 2.0  # seconds, doubling per attempt
BACKOFF_CAP = 60.0
RETRY_STATUS = {429, 500, 502, 503, 504}

# Order matters only for readability -- search terms, not classification.
# (Final disease_group is assigned by AI reading the fetched hit; see ROUTINE.md.)
DISEASE_QUERIES = {
    # JIA belongs under RA (owner, 2026-12-07). Full names only: the bare acronym
    # "JIA"[tiab] is the Chinese surname Jia and the herbal "Lian-Jia-San-Jie" --
    # 40 of its 44 records over 26 weeks. The full names add 8.4 a week, cleanly;
    # "juvenile rheumatoid arthritis" was already inside the RA phrase.
    "RA": ('("rheumatoid arthritis"[tiab] OR "juvenile idiopathic arthritis"[tiab]'
           ' OR "juvenile arthritis"[tiab] OR "juvenile chronic arthritis"[tiab])'),
    "PsA/SpA": '("psoriatic arthritis"[tiab] OR "spondyloarthritis"[tiab] OR "ankylosing spondylitis"[tiab])',
    "SLE": '("systemic lupus erythematosus"[tiab] OR "lupus"[tiab])',
    "IIM": '("myositis"[tiab] OR "dermatomyositis"[tiab] OR "inclusion body myositis"[tiab] OR "antisynthetase syndrome"[tiab])',
    # GCA lives with PMR, not here -- the two are one clinical spectrum.
    "Vasculitis": '("vasculitis"[tiab] OR "ANCA"[tiab] OR "granulomatosis with polyangiitis"[tiab] OR "eosinophilic granulomatosis"[tiab] OR "takayasu arteritis"[tiab] OR "IgA vasculitis"[tiab] OR "henoch-schonlein"[tiab] OR "cryoglobulinemic vasculitis"[tiab]'
                   # Behçet under Vasculitis (owner, 2026-12-07): +5.8/wk. PubMed folds
                   # the cedilla, so one spelling finds Behçet and Behcet alike.
                   ' OR "behcet"[tiab])',
    "PMR/GCA": '("polymyalgia rheumatica"[tiab] OR "giant cell arteritis"[tiab] OR "temporal arteritis"[tiab])',
    "Sjögren": '("sjogren syndrome"[tiab] OR "sjögren"[tiab])',
    "SSc": '("systemic sclerosis"[tiab] OR "scleroderma"[tiab])',
    # IgG4-RD had no query at all, so it reached the library only when a paper
    # happened to also say "vasculitis" or "ANCA" -- 131 of the 148 records
    # this clause returns over the 190 days to 2026-10-06 were missed outright,
    # a phase 2 trial of rilzabrutinib among them.
    #
    # "IgG4"[tiab] on its own is the same shape of collision as bare "TRAPS"
    # below: IgG4 is an antibody isotype long before it is a disease, so that
    # clause returns every "humanised IgG4 monoclonal antibody" paper in
    # rheumatology and oncology alike (58 extra records in the same window,
    # none of them about this disease). The requirement is therefore positive
    # context -- "-related", the word that turns the isotype into the entity --
    # not a NOT list of the isotype's uses. Spelled-out "immunoglobulin G4-
    # related" and the "IgG4-RD" abbreviation are named beside it because a
    # paper that uses only one of those forms in title and abstract is
    # otherwise invisible (one of them, IgG4-RD of the genitourinary system,
    # is in this window).
    #
    # The eponyms and "type 1 autoimmune pancreatitis" are IgG4-RD by
    # definition and are often written without naming IgG4 at all; they add 7
    # records over the window.
    #
    # "retroperitoneal fibrosis" is here too, unqualified, and the measurement
    # that first kept it out was the wrong measurement: it lumped RPF together
    # with bare "autoimmune pancreatitis", and the 28 records that pair added
    # were almost all AIP's. Measured apart, over the same 190 days, AIP adds
    # 18 records the rest of this clause misses (type 2 AIP, pancreatitis in
    # IBD, pancreatic-cancer mimics, endoscopic needle comparisons) while RPF
    # adds 7, five of them squarely in scope: a 24-case single-centre series,
    # a case series of idiopathic RPF, and a Rheumatol Int comparison of
    # intensive vs. less intensive immunosuppression. One a month, mostly
    # real, is a trade worth making; AIP's is not, so it stays out.
    #
    # Idiopathic RPF is included on purpose even when it is IgG4-NEGATIVE.
    # Chronic periaortitis / Ormond disease is the same clinic and the same
    # treatment decision as IgG4-related RPF, and splitting the seronegative
    # half of one entity into General would hide it from the reader looking
    # for it. Secondary RPF (malignancy, radiation, drugs, infection) does
    # arrive with it and is flagged, not dropped.
    #
    # "periaortitis" was measured alongside and left out: it added 2 records
    # over the window, both post-EVAR graft complications (one Listeria
    # infection), neither the idiopathic entity. "IgG4-related periaortitis"
    # already comes in on the IgG4 terms, and the RPF term covers the rest.
    # "IgG-4 related" is a THIRD spelling and a separate token sequence in
    # PubMed: the hyphen after IgG does not normalise away, so
    # "IgG4-related"[tiab] does not return it. The RPF term is what exposed
    # this -- PMID 42181957 (necrotising pancreatitis with hepatic artery
    # pseudoaneurysms, "suspected IgG-4 related disease") came in on
    # retroperitoneal fibrosis alone, and nothing in the IgG4 terms matches
    # it. Three records in the window use this spelling.
    "IgG4-RD": '("IgG4-related"[tiab] OR "IgG-4 related"[tiab] OR "immunoglobulin G4-related"[tiab] OR "IgG4-RD"[tiab] OR "Mikulicz disease"[tiab] OR "Riedel thyroiditis"[tiab] OR "Kuttner tumor"[tiab] OR "type 1 autoimmune pancreatitis"[tiab] OR "retroperitoneal fibrosis"[tiab] OR "Ormond disease"[tiab])',
    "Crystal": '("gout"[tiab] OR "gouty arthritis"[tiab] OR "calcium pyrophosphate"[tiab] OR "pseudogout"[tiab] OR "monosodium urate"[tiab])',
    # "TRAPS"[tiab] alone also matches the plain word "traps" wherever it
    # appears -- PubMed's [tiab] is case-insensitive. Excluding one phrase
    # ("neutrophil extracellular traps", the collision behind PMID 42598105)
    # only ever addressed one meaning of the word; the rest kept arriving,
    # every one of them from this clause: traffic-related air pollutants
    # ("TRAPs", PMID 42097215), a PARP inhibitor that "traps PARP1"
    # (41979035), mosquito traps (41932981), fly control for trachoma
    # (41895312), camera traps in a nature reserve (42751159). Blacklisting
    # meanings one at a time is unwinnable -- any noun can be trapped -- so
    # the acronym now has to appear alongside the vocabulary of the disease.
    # Naming the syndrome in full alongside it costs nothing and gains the
    # papers that never abbreviate: over the 190 days to 2026-09-23 this
    # clause returns 397 records where the old one returned 1334, while
    # catching 33 of 33 genuine TRAPS papers since 2025 against the old
    # clause's 31.
    "Autoinflammatory": '("VEXAS syndrome"[tiab] OR "autoinflammatory disease"[tiab] OR "familial mediterranean fever"[tiab] OR "adult-onset Still"[tiab] OR "cryopyrin-associated periodic syndrome"[tiab] OR "tumor necrosis factor receptor-associated periodic syndrome"[tiab] OR "tumour necrosis factor receptor-associated periodic syndrome"[tiab] OR "TNF receptor-associated periodic syndrome"[tiab] OR ("TRAPS"[tiab] AND ("periodic fever"[tiab] OR "periodic syndrome"[tiab] OR "autoinflammatory"[tiab] OR "autoinflammation"[tiab])))',
    "General": '("rheumatic disease"[tiab] OR "inflammatory rheumatic disease"[tiab] OR "rheumatology"[ti])',
}

# Naming four phrasings only moved the wall: "randomised, double-blind,
# placebo-controlled trial" contains none of them, so the last three clauses
# describe a trial by its design instead of by its name. They are deliberately
# loose -- a review discussing trials trips "double-blind" too -- and that is
# the right way round. A mistyped record is corrected three times over
# downstream (classify_evidence_type, the AI sanity-check, refresh_pending_types);
# a record never fetched is invisible to all three. Over 190 days the three
# clauses return 54 records the named phrasings miss, about two a week.
#
# The RCT clause spells out the phrasings journals actually use, not just the
# one PubMed's PublicationType is named after. A trial whose [pt] tag hasn't
# been assigned yet (every ahead-of-print record) rests entirely on the [tiab]
# arm, and JAMA house style is "a randomized CLINICAL trial" -- the string
# "randomized controlled trial" never appears in it. That silently lost
# PMID 42734930, an IVIG-in-myositis trial in JAMA Neurology, and ~a dozen
# other real trials over six months, two of them in Ann Rheum Dis / Lancet
# Rheumatol. British "-ised" spelling was missed the same way. This is the
# mirror of the PMID 42598105 problem below: there a loose phrase let a
# non-trial in, here a too-tight one kept real trials out. Widening [tiab]
# costs nothing in precision, since PROTOCOL_TITLE still drops the protocol
# and feasibility papers it newly returns, COMMENT_TITLE still drops the
# correspondence, and classify_evidence_type still lets PubMed's own tag win
# once indexing catches up.
EVIDENCE_FILTERS = {
    "RCT": ('("Randomized Controlled Trial"[pt] OR "randomized controlled trial"[tiab]'
            ' OR "randomized clinical trial"[tiab] OR "randomised controlled trial"[tiab]'
            ' OR "randomised clinical trial"[tiab] OR "randomly assigned"[tiab]'
            ' OR "double-blind"[tiab] OR "placebo-controlled"[tiab])'),
    # guideline[ti] since 2026-12-07: "The 2026 BSR Guideline for ... SARD-ILD"
    # (43039021) had no Guideline [pt] yet and no "recommendations" in its
    # title. +1.3 records a week across PubMed.
    "Guideline/consensus": ('("Guideline"[pt] OR "Practice Guideline"[pt] OR "Consensus Development Conference"[pt]'
                            ' OR "recommendations"[ti] OR guideline[ti] OR guidelines[ti])'),
    "Evidence synthesis": '("Systematic Review"[pt] OR "Meta-Analysis"[pt])',
    "Observational": '("Observational Study"[pt] OR "cohort study"[tiab] OR "case-control"[tiab] OR registry[tiab])',
    "Clinical case/survey": '("Case Reports"[pt] OR "case series"[tiab] OR survey[tiab])',
}

# Which query found a hit is a poor guide to what it is: the [tiab] clauses in
# EVIDENCE_FILTERS are deliberately loose, so a systematic review that merely
# mentions "randomized controlled trial" in its abstract is returned by the RCT
# query -- and since fetch_all_hits dedups first-wins, that label stuck.
# PubMed's own PublicationType is authoritative, so prefer it, most specific
# first. Falls back to the finding query only when the record carries none of
# these (common for ahead-of-print records not yet MeSH-indexed).
#
# "Review" (a narrative review, not a systematic one) is grouped with Evidence
# synthesis rather than left undecided: without it, a narrative review with no
# other PubMed type rested entirely on the finding-query fallback, which is
# exactly what mistagged PMID 42598105 (an obesity/diabetes review, itself
# off-topic and since removed -- see the Autoinflammatory query fix above) as
# an RCT: PubMed called it a plain Review, and its abstract's one mention of
# "randomized controlled trial" was actually a comment on RCT evidence not
# existing yet -- a phrase [tiab] search can't tell from the real thing.
EVIDENCE_PRECEDENCE = [
    ("Guideline/consensus", {"Guideline", "Practice Guideline", "Consensus Development Conference"}),
    ("Evidence synthesis", {"Systematic Review", "Meta-Analysis"}),
    ("RCT", {"Randomized Controlled Trial"}),
    ("Observational", {"Observational Study"}),
    ("Clinical case/survey", {"Case Reports"}),
    # Bare "Review" (narrative, not systematic) sits last on purpose: PubMed
    # commonly tags a "case report and review of the literature" with both
    # Case Reports and Review, and that's a case report, not a synthesis --
    # the more specific tag above must win. This branch only ever fires when
    # nothing more specific applies.
    ("Evidence synthesis", {"Review"}),
]


DECISIVE_TYPES = set().union(*(tags for _, tags in EVIDENCE_PRECEDENCE))


def has_decisive_type(publication_types) -> bool:
    """Whether PubMed has assigned a type we can classify on."""
    return bool(set(publication_types) & DECISIVE_TYPES)


def fetch_publication_types(pmids: list) -> dict:
    """
    PMID -> its PublicationType list, for records already in the library.
    Used to re-check records that reached us before PubMed indexed them.
    """
    session = _session()
    out = {}
    for i in range(0, len(pmids), 200):
        root = _efetch(session, pmids[i:i + 200])
        time.sleep(REQUEST_DELAY)
        for pubmed_article in root.findall(".//PubmedArticle"):
            pmid = _text(pubmed_article.find(".//PMID"))
            if not pmid:
                continue
            out[pmid] = sorted({
                t for t in (_text(x) for x in
                            pubmed_article.findall(".//PublicationTypeList/PublicationType"))
                if t
            })
    return out


# A title asserting what the article IS ("...a systematic review", "...a
# meta-analysis") is a stronger signal than a [tiab] phrase match anywhere in
# the abstract -- e.g. PMID 42228337, "Split vs. single-dose oral methotrexate
# in rheumatoid arthritis: a meta-analysis", fell back to RCT, from the RCT
# query's [tiab] clause, despite its own title saying what it is. Checked
# before PublicationType so it can't be outranked by a stale/absent PubMed
# tag, but PublicationType still wins if both are present and disagree --
# this is a fallback signal, not an override.
TITLE_ASSERTS_SYNTHESIS = re.compile(
    r":\s*a(n)?\s+(systematic review|meta-analysis)\b", re.IGNORECASE)


def classify_evidence_type(publication_types, fallback: str, title: str = "") -> str:
    types = set(publication_types)
    if not (types & DECISIVE_TYPES) and TITLE_ASSERTS_SYNTHESIS.search(title):
        return "Evidence synthesis"
    for name, tags in EVIDENCE_PRECEDENCE:
        if types & tags:
            return name
    return fallback


# "Comment" is secondary literature about someone else's article, not evidence
# in its own right -- e.g. PMID 42587046, an editorial on a losartan/uric-acid
# trial, which otherwise fell to the RCT query's [tiab] fallback and displayed
# as an RCT. "Editorial" alone is NOT excluded: a society's own recommendations
# are sometimes published in that format (PMID 41652650, the Qazaq College of
# Rheumatology's guidance), and that is real content, not commentary.
# "Retraction Notice" is the notice itself, a separate record from the paper
# it retracts; "Retraction of Publication" and "Retracted Publication" cover
# the other two sides of that and were already here. A "Clinical Trial
# Protocol" describes a trial that has not reported yet -- it was being typed
# RCT and landing in the default view as if it had results.
EXCLUDE_TYPES = {"Preprint", "Published Erratum", "Retraction of Publication",
                 "Retracted Publication", "Retraction Notice",
                 "Clinical Trial Protocol", "Comment"}

# Comment letters carry PublicationType "Letter", identical to a letter with
# real content (a case report, a consensus statement) -- PubMed's structured
# fields don't distinguish them. Title wording is the only signal available
# without reading the abstract, and MEDLINE's own convention for a comment
# letter is to open with one of these phrases.
#
# Two spellings were missing and both arrived in the same 2026-11-09 run, on
# the same exchange in J Am Acad Dermatol: the critique came in as "RE:
# Hydroxychloroquine Use and 5-Year Cardiometabolic Profile..." (42977166) and
# the authors' answer as 'Response to, "RE: ..."' (42977168). The first never
# matched because a bare "RE:" wasn't listed; the second because the phrase was
# followed by a comma where this pattern allowed only a colon or a space. Both
# were flagged by hand as correspondence. Measured over the 24-month library,
# the two additions match those two records and nothing else -- no real paper
# in it opens "RE:", and the only other title starting "Response" is "Response
# of ultrasound-assessed synovitis to baricitinib" (42025496), which the
# "response to" arm cannot reach.
# A plural opening was the third time this list came up one word short. The
# 2026-11-11 run met PMID 43001412, a Letter titled "Comments on: Real-World
# Data of Tofacitinib Versus Tumor Necrosis Factor Inhibitors..." -- a comment
# on someone else's cohort study, which "comment on" could not reach because
# the author wrote it plural. Measured over the 24-month library the plural
# arm matches no record at all, and over the run's own 136 hits it matches
# that one Letter, so it costs nothing in recall.
#
# A title ending in "reply" is the other common shape -- "Dr. Singh et al
# reply.", "Authors' reply.", Rheumatology (Oxford)'s "Comment on: X: reply."
# -- and it arrives in bulk once the top journals are read in full. Measured
# 2026-12-07: 35 titles in the tier-2 journals over 26 weeks end that way, all
# 35 reply letters, and none of the 2942 library titles does.
COMMENT_TITLE = re.compile(
    r"^(comments? on|correspondence on|reply to|response to)\s*[:,\s]|^re\s*:|\breply\.?\s*$"
    # "Letter to (the editor)...", "Authors' reply ...", "In reply ..." -- added
    # 2026-12-07: 12 of 25 such titles over 26 weeks; every one a letter, and
    # 3 had reached the library because PubMed hadn't tagged them Comment yet.
    r"|^(an? )?letters? to\b|^authors?'? (reply|response)\b|^in reply\b",
    re.IGNORECASE)

# A protocol/feasibility/pilot paper describes a trial that hasn't produced
# results yet -- a plan to generate evidence, not evidence itself. PubMed
# rarely tags these with anything beyond "Journal Article", so nothing here
# stops the RCT query's [tiab] clause (which fires on the mere phrase
# "randomized controlled trial", future tense included) from mislabelling
# them as completed RCTs, e.g. PMID 42592900, a gout self-management app
# whose abstract says it tests "the overall feasibility of a FUTURE
# randomized controlled trial" -- the opposite of being one. When the actual
# trial is later published with results, that record arrives on its own
# merits; this only excludes the preparatory paper.
#
# "study design of" joined the list after PMID 42991098, "VERANDA-SSc: study
# design of a phase III, randomised, placebo-controlled trial", whose abstract
# says the trial "will investigate" -- it arrived as a completed RCT in a tier-3
# journal. It is kept narrow deliberately. A bare "\bstudy design\b" matches the
# same single record over the 24-month library, so the words "of"/"and" cost no
# recall while keeping meta-research about trial design out; and the obvious
# neighbour "\btrial design\b" was measured and rejected, because the only record
# it matches is PMID 42785113, "Consensus recommendations for optimal trial
# design and reporting of core domains in urate-lowering trials" -- a real
# consensus paper this would have thrown away.
PROTOCOL_TITLE = re.compile(
    r"\bfeasibility (study|trial)\b|\bstudy protocol\b|\bprotocol for\b|"
    r"^protocol\b|\bpilot (study|trial)\b|\brationale and design\b|"
    r"\bstudy design (of|and)\b",
    re.IGNORECASE)

# Myositis ossificans is heterotopic bone in muscle -- an orthopaedic lesion
# that shares a word with inflammatory myopathy and nothing else. It arrived
# three times in the 2026-10-12 run alone (PMIDs 42851920, 42851928, 42859843),
# each flagged by hand with the same reason, which is the signal in ROUTINE.md
# to write the rule instead of re-flagging it every week. Fibrodysplasia
# ossificans progressiva (the genetic bone disease once called "myositis
# ossificans progressiva") and bare "heterotopic ossification" are the same
# entity under its other names, and reach us the same way.
#
# Note the route in: PubMed's [tiab] covers author keywords as well as title
# and abstract, so the IIM query's "myositis"[tiab] matches a paper whose only
# myositis is the word "myositis ossificans" in its keyword list -- which is
# how PMID 42699877 (pelvic heterotopic ossification) got here with neither
# phrase in its title.
OSSIFICANS_TITLE = re.compile(
    r"\b(myositis|fibrodysplasia) ossificans\b|\bheterotopic ossification\b",
    re.IGNORECASE)

# ...but the drop is gated on the record having no other reason to be here.
# "Heterotopic ossification after hip arthroplasty in ankylosing spondylitis"
# is a real paper shape, and it belongs under PsA/SpA. So the ossification
# phrases are struck out of the record's searchable text and what remains is
# asked whether any rheumatic subject survives; only a record left with
# nothing is dropped. Same shape as the TRAPS fix above -- a positive context
# requirement, not a NOT list. Over the 24-month library this gate never had
# to save a record, so it is insurance against the shape rather than a
# measured save; the four it drops were all flagged off-topic by hand.
#
# "myositis" is deliberately left unanchored at the front so it also matches
# dermatomyositis and polymyositis -- an anchored \bmyositis\b does not, and
# with it this gate dropped "Myositis ossificans mimicking a flare of juvenile
# dermatomyositis". It cannot match back into the ossification phrases: those
# are struck out before this runs.
RHEUM_SUBJECT = re.compile(
    r"myositis\b|\bmyopath|rheumatoid|psoriatic|spondyl|lupus|antisynthetase|"
    r"vasculit|ANCA|polyangiitis|arteritis|polymyalgia|sj[oö]gren|"
    r"systemic sclerosis|scleroderma|\bgout\b|pseudogout|pyrophosphate|igg-?4|"
    r"periodic fever|autoinflammat|still'?s disease|beh[cç]et|juvenile idiopathic",
    re.IGNORECASE)


def is_ossificans_only(title: str, keywords: list, abstract_sections: list) -> bool:
    """
    Whether an ossification lesion is this record's only link to the library.

    Gated on the title so a passing mention in an abstract can't drop a real
    paper; the keywords and abstract are read only to look for a rheumatic
    subject that would keep it.
    """
    if not title or not OSSIFICANS_TITLE.search(title):
        return False
    searchable = " ".join(
        [title] + list(keywords or [])
        + [s.get("text") or "" for s in (abstract_sections or [])]
    )
    return not RHEUM_SUBJECT.search(OSSIFICANS_TITLE.sub(" ", searchable))

# A veterinary journal does not publish human rheumatology, and the disease
# queries reach into them constantly: "Canis lupus" is a lupus match, blackleg
# in cattle and masticatory muscle myositis in a dog are myositis matches. The
# 2026-11-09 run flagged seven by hand in one sweep -- a wolf's faecal
# microbiome (42983427), a canine forensic autopsy (42939154), clostridial
# myonecrosis in cattle (42983528), Sarcocystis in a dog (42965615), canine
# blepharitis (42928512), 18F-FDG PET in a septic dog (42960181) and an
# erysipelas outbreak in pheasants (42937681) -- which is the signal in
# ROUTINE.md to write the rule rather than re-flag the shape every week.
#
# Measured over the 24-month library this matches 11 records of 2446, and all
# 11 had already been flagged off-topic by hand: no record it drops was one
# anybody wanted. That is why this one is decided by the journal alone, with
# no is_ossificans_only-style rheumatic-subject gate -- there is no human
# rheumatology paper in Can Vet J to protect. It also closes part of the
# preclinical-noise gap ROUTINE.md describes (the loose RCT design clauses
# match "rats were randomly assigned" like any other phrasing), though only
# the part that is published in veterinary journals; an animal study in a
# human journal still needs a flag.
#
# \b anchors matter: "vet" must not match "Veterans", and "animal" must not
# match "Animal" inside a longer word. The names are ISO abbreviations, which
# is what we store -- Can Vet J, Vet Ophthalmol, Vet Res Commun, BMC Vet Res,
# Avian Dis, Animals (Basel), Equine Vet J.
VET_JOURNAL = re.compile(r"\b(vet|veterin\w*|animals?|avian|equine)\b", re.IGNORECASE)

# Only English- and Danish-language articles. Applied twice: as a PubMed search
# filter (LANGUAGE_FILTER, so we don't fetch what we'd discard) and again on the
# parsed <Language> tags (ALLOWED_LANGUAGES), which are authoritative.
ALLOWED_LANGUAGES = {"eng", "dan"}
LANGUAGE_FILTER = '(english[la] OR danish[la])'

# How far ahead of today an article date can sit before it's treated as a
# typo rather than a post-dated issue. See _parse_date.
FUTURE_DATE_TOLERANCE_DAYS = 120

# Four journal classes, in the viewer's words: top medicine / top rheumatology /
# rheumatology / everything else. Names below are PubMed's ISO abbreviation
# (MedlineJournalInfo/ISOAbbreviation), the canonical short form PubMed itself
# uses, so exact lookups need no fuzzy matching.
TIER1_JOURNALS = {
    "N Engl J Med", "Lancet", "JAMA", "BMJ", "Ann Intern Med", "Nat Med",
    "NEJM Evid", "JAMA Intern Med", "JAMA Netw Open", "EClinicalMedicine",
}
TIER2_JOURNALS = {
    "Ann Rheum Dis", "Arthritis Rheumatol", "Lancet Rheumatol", "Nat Rev Rheumatol",
    "Rheumatology (Oxford)", "RMD Open", "Semin Arthritis Rheum", "J Rheumatol",
    "Arthritis Care Res (Hoboken)", "Arthritis Res Ther",
}

# The Lancet's regional titles only ever appear with a suffix -- Lancet Reg
# Health Eur, ... Am, ... West Pac -- so an exact key would never match.
#
# The JAMA specialty titles are the same shape and were the same oversight:
# JAMA Intern Med and JAMA Netw Open were listed by hand above, so JAMA Neurol,
# JAMA Dermatol, JAMA Cardiol and the rest fell to tier 4 -- below a minor
# rheumatology journal -- and the default T1-T3 view hid them outright. That
# buried PMID 42734930, the JAMA Neurology IVIG-in-myositis trial. The prefix
# covers the whole family the way "Lancet Reg Health" covers the regionals;
# tier is a judgment about the journal, not about how close its subject sits
# to rheumatology, and the disease queries already decide the latter.
TIER1_PREFIXES = ("Lancet Reg Health", "JAMA ")

# Tier 3 is open-ended by design: new rheumatology journals appear constantly,
# and an explicit list would always lag behind them. Matching the name keeps it
# self-maintaining. \brheum (not rheumat) so "Int J Rheum Dis" is caught, and
# no bare "arthro" -- that pulled in arthroplasty, which is orthopaedics.
RHEUM_JOURNAL = re.compile(
    r"\brheum|reumat|arthrit|lupus|scleroder|sj[oö]gren|myositis|vasculit|"
    r"spondyl|musculoskelet|osteoarthr|\bgout\b|connective tissue", re.IGNORECASE)
NON_RHEUM_JOURNAL = re.compile(r"radiol|arthroplast|surg|orthop", re.IGNORECASE)

# Rheumatology journals whose names carry none of the keywords above.
TIER3_JOURNALS = {"Joint Bone Spine"}

# Musculoskeletal/orthopaedic journals that RHEUM_JOURNAL's "musculoskelet" arm
# would put in tier 3. Measured 2026-12-07 as the share of each journal's
# records over 26 weeks that match a disease query: 3%, 6% and 10%, against
# 63-99% for the rheumatology journals (Best Pract Res Clin Rheumatol, 21%, is
# a rheumatology review journal and stays). Tier 4, so the any-type path
# doesn't read them whole.
MSK_NOT_RHEUM_JOURNALS = {"BMC Musculoskelet Disord", "J Back Musculoskelet Rehabil",
                          "Musculoskeletal Care"}


def journal_tier(iso_abbrev: str) -> int:
    """1 top medicine, 2 top rheumatology, 3 rheumatology, 4 everything else."""
    if iso_abbrev in TIER1_JOURNALS or iso_abbrev.startswith(TIER1_PREFIXES):
        return 1
    if iso_abbrev in TIER2_JOURNALS:
        return 2
    if iso_abbrev in MSK_NOT_RHEUM_JOURNALS:
        return 4
    if iso_abbrev in TIER3_JOURNALS:
        return 3
    if RHEUM_JOURNAL.search(iso_abbrev) and not NON_RHEUM_JOURNAL.search(iso_abbrev):
        return 3
    return 4


def _session() -> requests.Session:
    s = requests.Session()
    s.params = {"tool": TOOL_NAME}
    if CONTACT_EMAIL:
        s.params["email"] = CONTACT_EMAIL
    if API_KEY:
        s.params["api_key"] = API_KEY
    return s


def _get(session: requests.Session, endpoint: str, params: dict, timeout: int):
    """
    One E-utilities GET, retried through the transient failures NCBI returns
    under load. Transport only -- it neither reads nor rewrites the payload,
    so what the parsers see is unchanged. A non-retryable error (a malformed
    query, say) still raises on the first attempt.
    """
    return _request(session, "GET", endpoint, params, timeout)


def _post(session: requests.Session, endpoint: str, params: dict, timeout: int):
    """_get as a POST, for a term too long for a URL. Same retries."""
    return _request(session, "POST", endpoint, params, timeout)


def _request(session: requests.Session, method: str, endpoint: str, params: dict, timeout: int):
    delay = BACKOFF_START
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            if method == "POST":
                # The session's own params (tool, email, api_key) still go on
                # the URL, as requests does for every method.
                resp = session.post(f"{EUTILS}/{endpoint}", data=params, timeout=timeout)
            else:
                resp = session.get(f"{EUTILS}/{endpoint}", params=params, timeout=timeout)
        except requests.exceptions.RequestException as exc:
            failure = exc
        else:
            if resp.status_code not in RETRY_STATUS:
                resp.raise_for_status()
                return resp
            failure = requests.exceptions.HTTPError(
                f"{resp.status_code} from {endpoint}", response=resp)
            # NCBI sometimes says how long to wait. Its number beats ours.
            retry_after = (resp.headers.get("Retry-After") or "").strip()
            if retry_after.isdigit():
                delay = min(max(delay, float(retry_after)), BACKOFF_CAP)
        if attempt == MAX_ATTEMPTS:
            raise failure
        time.sleep(delay)
        delay = min(delay * 2, BACKOFF_CAP)


# esearch hands back at most this many PMIDs. It was 200, which a weekly query
# never reached (26 was the largest on 2026-12-07) but a long window did,
# silently: Jun-Sep 2026 had 1119 matching records missing from the library,
# and any backfill over months would have truncated the same way. 9999 is
# PubMed's own ceiling for a single esearch page.
ESEARCH_RETMAX = 9999


def _esearch(session: requests.Session, term: str, mindate: str, maxdate: str,
             datetype: str = "edat") -> list:
    """
    datetype "edat" (Entrez date: the week a record first appears) for the
    normal sweep; "mhda" (MeSH date) for the late-indexing pass -- see
    PT_CLAUSES. The disease clauses OR'd together don't fit a GET URL in some
    callers, so this POSTs.
    """
    resp = _post(
        session,
        "esearch.fcgi",
        {
            "db": "pubmed",
            "term": term,
            "retmax": ESEARCH_RETMAX,
            "retmode": "json",
            "datetype": datetype,
            "mindate": mindate,
            "maxdate": maxdate,
        },
        timeout=60,
    )
    return resp.json().get("esearchresult", {}).get("idlist", [])


def _efetch(session: requests.Session, pmids: list) -> ET.Element:
    resp = _get(
        session,
        "efetch.fcgi",
        {
            "db": "pubmed",
            "id": ",".join(pmids),
            "rettype": "abstract",
            "retmode": "xml",
        },
        timeout=60,
    )
    return ET.fromstring(resp.content)


def _text(el):
    return "".join(el.itertext()).strip() if el is not None else None


def _parse_abstract(article: ET.Element) -> list:
    sections = []
    for ab in article.findall(".//Abstract/AbstractText"):
        label = ab.get("Label")
        text = _text(ab)
        if text:
            sections.append({"label": label, "text": text})
    return sections


def _parse_keywords(pubmed_article: ET.Element) -> list:
    return [t for t in (_text(k) for k in pubmed_article.findall(".//KeywordList/Keyword")) if t]


def _date_parts(el) -> datetime:
    """Build a datetime from an element holding Year/Month/Day children."""
    if el is None:
        return None
    year = _text(el.find("Year"))
    month = _text(el.find("Month")) or "01"
    day = _text(el.find("Day")) or "01"
    if not year:
        return None
    try:
        month_num = int(month) if month.isdigit() else datetime.strptime(month[:3], "%b").month
        return datetime(int(year), month_num, int(day))
    except (ValueError, TypeError):
        return None


def _parse_date(pubmed_article: ET.Element):
    """
    Publication date, preferring the article's own date. Journals legitimately
    post-date issues by a month or two (a September issue out in August), but
    anything past FUTURE_DATE_TOLERANCE_DAYS is a publisher metadata typo --
    e.g. PMID 42557168, stamped 2028 where every other field says 2026. In that
    case fall back to PubMed's own indexing date, which is also what the Entrez
    date window in _esearch already keys on.
    """
    cutoff = datetime.now() + timedelta(days=FUTURE_DATE_TOLERANCE_DAYS)
    candidates = (
        ".//ArticleDate",
        ".//PubDate",
        ".//History/PubMedPubDate[@PubStatus='pubmed']",
        ".//History/PubMedPubDate[@PubStatus='entrez']",
    )

    implausible = None
    for path in candidates:
        parsed = _date_parts(pubmed_article.find(path))
        if parsed is None:
            continue
        if parsed <= cutoff:
            return parsed.strftime("%Y-%m-%d")
        if implausible is None:
            implausible = parsed

    # Every candidate was far-future: keep the first rather than drop the hit.
    return implausible.strftime("%Y-%m-%d") if implausible else None


# Translational and animal research is out of scope (owner, 2026-12-07). The
# deterministic half of that is animal work; human mechanistic studies are left
# to the AI step's `exclude` label (ROUTINE.md STEP 1), since nothing in a
# PubMed record separates them from clinical research.
#
# Two signals. MeSH "Animals" without "Humans" is exact once a record is
# indexed: over the 3072-record library on 2026-12-07 it matched 19, all 19
# animal or veterinary (18 already hand-flagged). Indexing lags by weeks, so
# the title stands in until then. Case-sensitive on purpose, with an optional
# capital: a case-blind "rabbit" matched the RABBIT-SpA register (42881477),
# the German biologics registry, and "RAT"/"MOUSE" are study acronyms too.
# Over the library the title rule matches 9 records, all animal studies.
ANIMAL_TITLE = re.compile(
    r"\b(?:[Mm]ice|[Mm]ouse|[Mm]urine|[Rr]ats?|[Rr]odents?|[Zz]ebrafish|[Rr]abbits?|[Pp]orcine|"
    r"[Pp]iglets?|[Mm]inipigs?|[Cc]ollagen-induced arthritis|[Aa]djuvant[- ]induced arthritis|"
    r"MRL/lpr|NZB|[Pp]ristane)\b")


def is_animal_study(pubmed_article: ET.Element, title: str) -> bool:
    mesh = {_text(d) for d in pubmed_article.findall(".//MeshHeadingList/MeshHeading/DescriptorName")}
    if "Animals" in mesh and "Humans" not in mesh:
        return True
    return bool(ANIMAL_TITLE.search(title or ""))


def _parse_article(pubmed_article: ET.Element, evidence_type: str) -> dict:
    article = pubmed_article.find(".//Article")
    if article is None:
        return None

    pub_types = {_text(pt) for pt in article.findall(".//PublicationTypeList/PublicationType")}
    if pub_types & EXCLUDE_TYPES:
        return None

    title = _text(article.find("ArticleTitle"))
    if title and (COMMENT_TITLE.search(title) or PROTOCOL_TITLE.search(title)):
        return None

    # An article can carry several <Language> tags; keep it if any is allowed.
    languages = [t.lower() for t in (_text(l) for l in article.findall(".//Language")) if t]
    if not set(languages) & ALLOWED_LANGUAGES:
        return None

    # The finding query is only a fallback; PubMed's own type wins.
    evidence_type = classify_evidence_type(pub_types, evidence_type, title)

    pmid = _text(pubmed_article.find(".//PMID"))
    date = _parse_date(pubmed_article)
    if not (pmid and title and date):
        return None

    authors = article.findall(".//AuthorList/Author")
    last_names = [_text(a.find("LastName")) for a in authors if _text(a.find("LastName"))]
    first_author = last_names[0] if last_names else "Unknown"
    last_author = last_names[-1] if last_names else first_author

    iso_abbrev = _text(article.find(".//Journal/ISOAbbreviation")) or "Unknown"
    if VET_JOURNAL.search(iso_abbrev):
        return None
    tier = journal_tier(iso_abbrev)

    abstract_sections = _parse_abstract(article)
    # No abstract, no record (owner, 2026-12-07): letters, clinical images, short
    # comment pieces and editorials make up nearly all of them, and there is
    # nothing to label or read. Not logged in excluded.json: if PubMed adds an
    # abstract later, a later window may still pick the paper up.
    # Guidelines are exempt (owner, same day): societies often publish them
    # without one -- the 2026 BSR SARD guideline (43039021) among them.
    if not "".join(s.get("text") or "" for s in abstract_sections).strip():
        if evidence_type != "Guideline/consensus":
            return None
        abstract_sections = [{"label": None, "text": ""}]

    keywords = _parse_keywords(pubmed_article)

    # Checked here rather than beside COMMENT_TITLE/PROTOCOL_TITLE above
    # because its gate reads the keywords and abstract, which aren't parsed
    # yet up there.
    if is_ossificans_only(title, keywords, abstract_sections):
        return None

    if is_animal_study(pubmed_article, title):
        return None

    raw_text = title + " " + " ".join(s["text"] for s in abstract_sections)

    return {
        "pmid": pmid,
        "languages": languages,
        "publication_types": sorted(pub_types),
        "journal": iso_abbrev,
        "first_author": first_author,
        "last_author": last_author,
        "date": date,
        "title": title,
        "abstract_sections": abstract_sections,
        "keywords": keywords,
        "evidence_type": evidence_type,
        "tier": tier,
        "raw_text": raw_text,
    }


def most_specific_type(evidence_types) -> str:
    """The most specific of several matching evidence types (EVIDENCE_PRECEDENCE)."""
    for name, _ in EVIDENCE_PRECEDENCE:
        if name in evidence_types:
            return name
    return sorted(evidence_types)[0]


# The [pt] half of EVIDENCE_FILTERS. PubMed adds these at MeSH indexing,
# weeks after a record's Entrez date, so a record that matches only through
# one is invisible in its own week and -- searched by Entrez date -- never
# again: 285 such records over the 12 weeks to 2026-12-07, 24 a week, among
# them a phase III bimekizumab RCT (42860055). The late-indexing pass searches
# these by MeSH date instead. No type is recorded for it: a [pt] tag is
# decisive, so classify_evidence_type reads the type off the record itself.
PT_CLAUSES = ('("Randomized Controlled Trial"[pt] OR "Guideline"[pt] OR "Practice Guideline"[pt]'
              ' OR "Consensus Development Conference"[pt] OR "Systematic Review"[pt]'
              ' OR "Meta-Analysis"[pt] OR "Observational Study"[pt] OR "Case Reports"[pt])')

# Where AI reads everything relevant instead of what an evidence filter lets
# through (owner's decision, 2026-12-07): the top rheumatology journals in
# full, and in top-medical and other rheumatology journals every record a
# disease query matches, whatever its type. Measured over 26 weeks the filters
# had fetched 261 of 787 disease-matched records in seven top rheumatology
# journals; a hand-labelled sample of the rest was 61% clinical evidence.
# Tier 4 keeps the evidence filters: there, without them, 28% of a sample was
# off topic altogether (insects, dogs, IBD) -- the disease queries' own false
# positives, which the filters had been masking. Not tier 3 in full either:
# BMC Musculoskelet Disord alone would add ~15 orthopaedic records a week.
FULL_JOURNALS = sorted(TIER2_JOURNALS)
ANY_TYPE_MAX_TIER = 3

# A record found only by the tier paths matched no evidence query, so there is
# no query-derived type to fall back on. It gets this placeholder and is marked
# type_basis "default": the AI step must set its type (ROUTINE.md STEP 1).
UNTYPED_FALLBACK = "Observational"


def fetch_all_hits(days: int = 7, evidence_types: list = None, end: datetime = None) -> list:
    """
    Runs the PubMed sweep for the past `days` days and returns deduped hit
    dicts (no disease_group set -- that's assigned afterward by AI, per
    ROUTINE.md). Four paths, each hit marked with the ones that found it in
    `found_by`, and with `type_basis` ("pubmed" / "query" / "default") saying
    where its evidence_type came from:
      evidence     -- disease AND evidence filter, all journals (Entrez date)
      late-indexed -- disease AND [pt] clauses, by MeSH date (PT_CLAUSES)
      any-type     -- disease query alone, kept for tier <= ANY_TYPE_MAX_TIER
      full-journal -- everything in FULL_JOURNALS (tier 2)
    `found_by` and `type_basis` are for the run report and the AI step;
    update_library doesn't store them.

    days: the weekly run does NOT pass the 7-day default -- it passes
    update_library.days_since_last_run(), which measures the gap back to the run
    that actually reached library.json. A week whose pull request never merged
    leaves the file behind, and only a wider window recovers it. Re-fetching is
    free (update_library dedups by PMID), so the default is a floor, not a
    recommendation.

    evidence_types: restrict to a subset of EVIDENCE_FILTERS' keys (e.g. for a
    backfill covering a much longer window). Given, it also turns the three
    extra paths off -- a narrowed backfill asks for exactly those queries.
    Omitted (the weekly run), all five types and all four paths.

    end: the last day of the window (default today). A backfill passes it to walk
    an old stretch in weekly chunks -- each path keeps at most ESEARCH_RETMAX
    PMIDs per query, so a single months-long window is not safe.
    """
    all_paths = evidence_types is None
    evidence_types = evidence_types or list(EVIDENCE_FILTERS.keys())

    today = end or datetime.now()
    mindate = (today - timedelta(days=days)).strftime("%Y/%m/%d")
    maxdate = today.strftime("%Y/%m/%d")

    session = _session()

    # Phase 1 -- search only, recording every evidence query that returned each
    # PMID. Articles routinely match several: the RCT filter's [tiab] clause
    # catches reviews that discuss trials, "survey" catches all sorts. Keeping
    # the whole set means the fallback below can pick the most specific one
    # rather than whichever query the loop happened to reach first.
    matched_types = {}
    found_by = {}

    def found(pmid, path):
        found_by.setdefault(pmid, set()).add(path)

    for disease_term in DISEASE_QUERIES.values():
        for evidence_type in evidence_types:
            term = f"{disease_term} AND {EVIDENCE_FILTERS[evidence_type]} AND {LANGUAGE_FILTER}"
            for pmid in _esearch(session, term, mindate, maxdate):
                matched_types.setdefault(pmid, set()).add(evidence_type)
                found(pmid, "evidence")
            time.sleep(REQUEST_DELAY)

    if all_paths:
        for disease_term in DISEASE_QUERIES.values():
            term = f"{disease_term} AND {PT_CLAUSES} AND {LANGUAGE_FILTER}"
            for pmid in _esearch(session, term, mindate, maxdate, datetype="mhda"):
                found(pmid, "late-indexed")
            time.sleep(REQUEST_DELAY)
            for pmid in _esearch(session, f"{disease_term} AND {LANGUAGE_FILTER}", mindate, maxdate):
                found(pmid, "any-type")
            time.sleep(REQUEST_DELAY)
        journals = " OR ".join(f'"{j}"[ta]' for j in FULL_JOURNALS)
        for pmid in _esearch(session, f"({journals}) AND {LANGUAGE_FILTER}", mindate, maxdate):
            found(pmid, "full-journal")
        time.sleep(REQUEST_DELAY)

    # Phase 2 -- fetch each PMID once. _parse_article prefers PubMed's own
    # PublicationType; the query-derived type is only its fallback.
    hits = []
    pmids = list(found_by)
    for i in range(0, len(pmids), 200):
        root = _efetch(session, pmids[i:i + 200])
        time.sleep(REQUEST_DELAY)
        for pubmed_article in root.findall(".//PubmedArticle"):
            pmid = _text(pubmed_article.find(".//PMID"))
            paths = found_by.get(pmid, set())
            queried = matched_types.get(pmid)
            fallback = most_specific_type(queried) if queried else UNTYPED_FALLBACK
            hit = _parse_article(pubmed_article, fallback)
            if hit is None:
                continue
            # The any-type path is only for tier 1-3: a tier-4 record it found
            # stays out unless another path brought it in too.
            if paths == {"any-type"} and hit["tier"] > ANY_TYPE_MAX_TIER:
                continue
            hit["found_by"] = sorted(paths)
            hit["type_basis"] = ("pubmed" if has_decisive_type(hit["publication_types"])
                                 else "query" if queried else "default")
            hits.append(hit)

    return hits


if __name__ == "__main__":
    results = fetch_all_hits()
    print(f"Fetched {len(results)} hits.")
    for h in results[:5]:
        print(f"  [{h['evidence_type']}] {h['journal']} (T{h['tier']}) — {h['title'][:80]}")
