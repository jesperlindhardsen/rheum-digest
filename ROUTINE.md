# Reuma-evidens — Weekly Digest Routine

## Role
Weekly rheumatology evidence digest. Runs autonomously, no prompts needed once set up.

## Architecture
- **fetch_pubmed.py** (deterministic script): runs the PubMed sweep — 60 disease × evidence
  queries plus three more paths (STEP 1, "Four search paths") — and parses XML —
  title/authors/dates/abstracts extracted verbatim, no AI involved
- **AI**: reads each fetched hit and assigns `disease_groups` — labels only, never touches
  the fetched content. While it's already reading the hit, it also sanity-checks
  `evidence_type` and flags suspected off-topic hits (see Step 1) — same labels-only
  discipline, just a second field
- **update_library.py** (deterministic script): dedups, buckets, writes `docs/data/library.json`
  (falls back to its own regex classifier only if AI didn't label a hit)
- **docs/index.html** (static page): reads `docs/data/library.json` client-side via JS — no regeneration needed per run
- **fetch_toc.py** (deterministic script): the latest issue's table of contents for seven
  rheumatology journals, written to `docs/data/toc.json` (STEP 2b). No AI, and nothing
  filtered out — a table of contents is the whole issue
- **digests/YYYY-MM-DD.md** (optional weekly snapshot): audit trail of that week's new items only

This split matters: AI's only touch on the data is assigning a category label — it never
generates, paraphrases, or edits a title, author, date, or abstract. Everything else is
pure code.

## STEP 0 — NOTHING TO DO (corrections no longer pass through this routine)
Corrections used to arrive as GitHub issues labelled `rettelse` that this step
applied to `library.json` before fetching. **That path is gone** — the site writes
corrections straight to Firestore instead, where they take effect immediately, so
there is nothing here for a run to pick up. No issues are created any more, and the
`rettelse` label is dead.

### How corrections work now
Every card has a "Rettelse" form (disease group(s), evidence type, "ekskludér helt";
a flagged card also gets "afvis flag", plus one-click **Ryd flag** and
**🗑 Fjern artikel** buttons). **No account is needed for any of it** — anyone reading the site can
correct it, flagged articles included. **An edit goes live immediately; it doesn't
queue for approval.** What keeps that safe is that it announces itself instead of
quietly looking like a normal record:

- The edit is written to the Firestore `overrides` collection with
  `acknowledged: false` (unreviewed). `by` is empty for everyone but the owner:
  without an account there is no identity to record, so the queue shows *that*
  something changed and when, not who did it.
- Every unreviewed record renders a slate `✎ rettet <dato>` line on its card, so
  anyone reading can see the record was touched (`af <navn>` only appears on the
  owner's own edits, which are the only ones carrying a name).
- The **`✎ N rettet`** badge that filters the page down to those records is
  rendered only for the owner — it's a review queue, and reviewing is the
  owner's job alone. Everyone else edits freely without carrying it.
- The owner gets two buttons there: **Behold ændring** (agree; sets
  `acknowledged`, the record keeps the change and drops off the badge) and
  **Fortryd ændring** (delete the override; the record falls straight back to
  what `library.json` says). A hidden card shows only these two -- the flag
  actions and the correction form are meaningless on something already gone.
- **Clearing the flag queue in bulk.** Signed in, every card in the flagged view
  carries a **Fjern** tick box beside "Ryd flag". Ticking one marks the card and
  raises a bar at the foot of the screen — *N* markeret, **Vælg alle**, **Fjern N
  valgte** — and the removal goes out as one Firestore batch (chunked at 400;
  the SDK caps a batch at 500). Details that matter:
  - Ticking never redraws the list. Mid-way through a 253-card queue, a redraw
    would throw away where you had scrolled to.
  - The bar counts `flaggedSelectable()` — what is on screen after the search
    box and the group chips. Narrowing the search drops ticks that are no longer
    visible, so a removal can never reach a card you cannot see.
  - A failed write clears nothing: the ticks stay so the same set can be retried,
    and the offline bar says the write failed.
  - Leaving the flagged view drops the ticks; they belong to that pass through
    the queue.
  - **A card judged unfit arrives already ticked.** A record carrying
    `suggest_remove: true` (set by the weekly read, see STEP 1) has its box
    ticked on the way into the queue, so the obvious removals are one press of
    "Fjern N valgte" — still behind its confirm dialog. `seedBulkRemove()` does
    it once per visit and never on a redraw, or it would re-tick a card the
    owner had just unticked. It runs from `refresh()`, not the auth callback:
    that callback can fire before the bulk-selection code has been evaluated
    (the TDZ note above `rawLibrary`), and both ways in — the badge while signed
    in, signing in with the queue open — pass through `refresh()` anyway.
    The queue can't be opened before the overrides have loaded (library and
    overrides arrive in one `Promise.all`, and the badge is drawn from the
    merged list), so a flag already cleared with "Ryd flag" is never pre-ticked.
- That review view is the only place a *hidden* record can still be reached, which
  is why hidden records are kept in their own list rather than dropped — otherwise
  a wrongly hidden article would be invisible to the one person who can restore it.

`firestore.rules` enforces the parts that matter: only the owner may set
`acknowledged` (or an edit could mark itself reviewed and never surface) and only
the owner may delete. The owner's own edits are written already-acknowledged,
since there's nobody else to review them. The owner signs in with an address and password created by hand in the
Firebase console; nobody else signs in at all.

**Nothing from `library.json` or from an override is trusted as markup.** Every
record-derived value goes through `esc()` on its way into a template, and the few
that land inside an inline handler go through `escJs()` first, since the HTML
parser decodes entities before the JS is parsed. Two separate things made this
necessary. PubMed abstracts contain bare `<` in running text — PMID 42606328 has
`ULN <IgG4< 2 × ULN` — and the browser read that as a tag and swallowed the rest
of the section. And a correction is written by anyone reading the site, so an
`evidence_type` or a group name arrived as arbitrary text and was rendered raw.
`firestore.rules` is the other half: `valuesAreValid()` now checks the values as
well as the field names, so a correction may only choose from the groups and
evidence types the form itself offers. **The two lists in that function must stay
in step with `DISEASE_ORDER` and `EVIDENCE_ORDER` in `docs/index.html`** — a new
group added in the viewer and not in the rules is rejected as `permission-denied`,
which the page reports as a failed save.

**What stops a script rather than a person is App Check**, enforced in the Firebase
console rather than in the rules — it runs before them and rejects anything without
a token from the real page. That is a weaker guarantee than a login, and it is a
deliberate trade: hospital mail quarantines Firebase's sign-in links and the
quarantine isn't reachable from the account, so the alternative was no colleague
edits at all. Every edit is marked and revertible, which is what makes the weaker
gate tolerable here.

**When the correction layer is down, the page says so** — a bar under the header,
in two versions. If the startup read fails, corrections are neither shown nor
possible, and the edit controls come off the cards; the bar says the site is
showing the weekly edition without corrections. If a save fails, what's on screen
still holds and the buttons stay so a retry is possible. Without this a reader
can't distinguish an article whose correction never loaded from one nobody has
corrected, and the site would quietly present stale classifications as current.
Turning on App Check *enforcement* is the most likely way to trigger the first
version: enforcement applies to reads too, so a bad token takes the overrides with
it.

**Overrides are a read-time patch, and this routine never touches them.** A
correction takes effect on the live site immediately and stays in Firestore
indefinitely; it is never written back into `library.json`. Two consequences worth
knowing:

- `library.json` still holds the *original* classification for every corrected
  record. That's what makes **Fortryd** work at all, and it means nothing here is
  destructive — but it also means the underlying file drifts from what the site
  shows.
- Step 4's weekly markdown archive is generated from `library.json`, so an article
  recategorised via an override still appears under its original group there.

## STEP 1 — SEARCH (PubMed)
- Date window: **from the last run that actually reached `library.json`**, not a fixed
  week (Entrez EDAT). `update_library.days_since_last_run("docs/data/library.json")`
  returns the gap since `generated_at` plus a day of overlap, never less than 7, and
  that is what `fetch_all_hits(days=...)` takes. A normal week asks for 8 days; the
  week after a run that never landed asks for 15 and recovers it.
  - **Why this isn't the fixed 7 days it used to be.** On 2026-11-09 the library was
    two weeks stale: the 2026-11-02 run had searched, classified, committed and pushed
    135 records, and then its pull request sat unmerged (#28). Nothing failed, nothing
    logged an error, and `library.json` was simply a week behind. A 7-day window would
    have skipped that week permanently — the one failure mode this file keeps coming
    back to, because a mistyped record is corrected downstream by three different
    mechanisms and a record that was never fetched is invisible to all of them.
  - Re-fetching costs nothing: `update_library` dedups by PMID, so a wider window only
    means classifying some hits that are already in the library. Prefer the wider
    window whenever there is any doubt.
  - A record recovered this way carries the `first_seen` of the run that fetched it,
    not of the run that missed it. Don't backfill it to look otherwise; see the
    `first_seen` note in STEP 2.
- `fetch_pubmed.py` runs the 60 disease × evidence queries (12 groups × 5 types) and,
  since 2026-12-07, three further paths ("Four search paths" below) via PubMed
  E-utilities and parses results in code — title, journal, authors, PMID, date, and
  **structured abstract** (PubMed's labeled `AbstractText` sections — Background/Methods/
  Results/Conclusion — kept as separate `{label, text}` pairs) are extracted verbatim,
  untouched by AI. Preprints, errata, and comments/correspondence are discarded
automatically (see below).
- **Language**: English and Danish only. Enforced twice in `fetch_pubmed.py` — as a
  PubMed search filter (`LANGUAGE_FILTER`, so other languages are never fetched) and
  again on the parsed `<Language>` tags (`ALLOWED_LANGUAGES`), which are authoritative.
  An article tagged with several languages is kept if any one of them is allowed.
  Each record stores its `languages` list.
- **AI classifies** each hit into the most specific disease group it matches — a label
  assignment only, never a change to the fetched title/authors/abstract — and attaches
  it as `disease_groups` (a list) on the hit before handing it to `update_library.py`.
  `update_library.py`'s regex patterns (`DISEASE_PATTERNS`) are a fallback only, used
  if AI leaves a hit unclassified; General is the fallback category, not the first choice.
- **Cross-listing**: normally one group per hit. A second group is added only when the
  article genuinely covers both — the standing case being large-vessel vasculitis
  (GCA and Takayasu treated together), which belongs under Vasculitis *and* PMR/GCA.
  Not for passing mentions: a paper is cross-listed when both groups are its subject.
  Tab counts therefore sum to more than the record count; that's expected.

### Disease groups (12)
Display order (`DISEASE_ORDER` in `docs/index.html`, also used for digest grouping):
RA, PsA/SpA, PMR/GCA, Crystal, SLE, IIM, Vasculitis, Sjögren, SSc, IgG4-RD,
Autoinflammatory, General

That order is for reading, not for classifying: `DISEASE_PATTERNS` in
`update_library.py` runs in its own precedence order (most specific first,
PMR/GCA ahead of Vasculitis, General last). Reordering one must not reorder the other.

`RA` includes juvenile idiopathic arthritis (owner, 2026-12-07): the query names
`"juvenile idiopathic arthritis"`, `"juvenile arthritis"` and `"juvenile chronic
arthritis"` in full (+8.4 records/wk). The bare acronym `JIA` is deliberately not a
search term — 40 of 44 sampled hits on it were the surname Jia. A JIA paper is RA,
cross-listed only where another group is its subject too (systemic JIA → also
Autoinflammatory, enthesitis-related → also PsA/SpA).

`Vasculitis` includes Behçet's disease (owner, 2026-12-07): `"behcet"[tiab]` is in
the query (+5.8 records/wk; PubMed folds the cedilla, so `behçet` matches too) and
`beh[cç]et` in the fallback regex. "Behçet-like" monogenic disease (A20
haploinsufficiency, RELA, etc.) stays under Autoinflammatory.

`PMR/GCA` covers polymyalgia rheumatica *and* giant cell arteritis (incl. temporal
arteritis) — one clinical spectrum, so GCA sits here rather than under Vasculitis.
`Crystal` is gout and CPPD/pseudogout. Classification checks PMR/GCA before
Vasculitis, since GCA matches both.

`IgG4-RD` is IgG4-related disease in all its organ manifestations (autoimmune
pancreatitis type 1, sclerosing cholangitis, retroperitoneal fibrosis,
dacryoadenitis/sialadenitis a.k.a. Mikulicz, Riedel thyroiditis, tubulointerstitial
nephritis, orbital and pulmonary disease, aortitis/periaortitis). It is the group
added last, in October 2026, and the gap it closed is worth stating plainly: there
had never been a query for it, so a paper reached the library only if it happened
to also say "vasculitis" or "ANCA". The 190-day sweep that the new clause recovered
returned 148 records, **131 of them never fetched at all** — among them a phase 2
trial of rilzabrutinib (PMID 42481271), the NEJM phase 3 of obexelimab (42233621)
and an NEJM clinical image of type 1 AIP (42555935). Its overlaps are real and
cross-list normally: ANCA-associated vasculitis (42482707, 42206045, 42105181) and
SLE (42133588, 42440567) both coexist with it.

**The clause requires the disease's vocabulary, not the isotype.** IgG4 is an
antibody subclass long before it is a disease, so `"IgG4"[tiab]` returns every
"humanised IgG4 monoclonal antibody" paper there is — 58 extra records over the
same window, none of them this disease, one of them a first-in-human RA trial
already in the library under RA. The gate is therefore the word that turns the
isotype into the entity (`"IgG4-related"`, with the spelled-out and `IgG4-RD`
forms beside it for papers that use only one of those), plus the eponyms and
`"type 1 autoimmune pancreatitis"`, which are IgG4-RD by definition and often
written without naming IgG4 at all. Same shape as the `TRAPS` fix below: a
positive context requirement, not a NOT list.

**There are three spellings, and PubMed treats them as three terms.** The hyphen
in `IgG-4` does not normalise away, so `"IgG4-related"[tiab]` does not return a
paper written "IgG-4 related disease" — PMID 42181957 among them, which reached
the library on `"retroperitoneal fibrosis"` alone and matches none of the IgG4
terms. `"IgG-4 related"[tiab]` is therefore named alongside, and the fallback
regex uses `igg-?4`. Worth remembering before trusting any single spelling of an
abbreviation that carries a number.

**`"retroperitoneal fibrosis"` is in the clause unqualified, and the measurement
that first kept it out was simply the wrong measurement.** It had been counted
together with bare `"autoimmune pancreatitis"`, the pair added 28 records of which
23 were gastroenterology noise, and both were dropped on that one number. Measured
apart over the same 190 days, the noise is almost all AIP's: AIP adds 18 records
the rest of the clause misses (type 2 AIP, pancreatitis in IBD, pancreatic-cancer
mimics, endoscopic needle comparisons), RPF adds 7 of which 5 are squarely in scope
— a 24-case single-centre series (42761729), a case series of idiopathic RPF
(42254113) and a Rheumatol Int comparison of intensive vs. less intensive
immunosuppression (42217044). One record a month, mostly real, is worth having; so
RPF is in and AIP stays out. The lesson is about the measuring, not the terms: two
candidate clauses counted as one can only ever justify keeping both or dropping
both, and the cheap one pays for the expensive one's noise.

**Idiopathic RPF belongs in this group even when it is IgG4-negative.** Chronic
periaortitis / Ormond disease is the same clinic, the same imaging and the same
treatment decision as IgG4-related RPF; splitting the seronegative half of one
entity into General would hide it from the reader looking for it. Secondary RPF
(malignancy, radiation, drugs, infection) arrives with the term and is flagged, not
dropped. `"periaortitis"` was measured alongside and left out — 2 records over the
window, both post-EVAR graft complications, neither the idiopathic entity — since
`IgG4-related periaortitis` already comes in on the IgG4 terms.

**Expect a high flag rate from this group** — 29 of 145 in the backfill, against
~14% for a normal week. IgG4 is a diagnostic *marker*, so the literature is full of
papers where an elevated IgG4 or an IgG4-RD differential is the only connection:
Castleman disease, Rosai-Dorfman, orbital xanthogranuloma, inflammatory
myofibroblastic tumours, lymphomas and liposarcomas mimicking IgG4-RD. These are
classified General and flagged, not dropped — several are genuinely useful to a
reader working through an IgG4-RD differential, which is exactly why the flag is a
pointer and not a verdict.

**Blacklisting the meanings of an ambiguous acronym one at a time is unwinnable.**
The `TRAPS` clause used to read `"TRAPS"[tiab] NOT "extracellular traps"[tiab]` —
one excluded meaning, and every other meaning of the word kept arriving: traffic-
related air pollutants (PMID 42097215), a PARP inhibitor that "traps PARP1"
(41979035), mosquito traps (41932981), fly control for trachoma (41895312), camera
traps in a nature reserve (42751159). Any noun can be trapped, so the acronym now
has to appear alongside the vocabulary of the disease itself ("periodic fever",
"periodic syndrome", "autoinflammatory", "autoinflammation"), and the syndrome's
full name is listed beside it for the papers that never abbreviate. Over the 190
days to 2026-09-23 the clause returns 397 records where the old one returned 1334,
while catching 33 of 33 genuine TRAPS papers since 2025 against the old clause's 31
— more precise *and* more sensitive, which is the shape to aim for: a positive
context requirement, not a growing NOT list.

**Bare acronyms are ambiguous and need disambiguation, in the PubMed query and in
`DISEASE_PATTERNS` alike.** `"TRAPS"[tiab]` alone also matches the plain word
"traps" wherever it appears — PubMed's `[tiab]` is case-insensitive — which pulled
in basic-science papers about "neutrophil extracellular traps" (NETs) with no
rheumatology content at all (PMID 42598105, an obesity/diabetes review). The
query now excludes the exact phrase `"extracellular traps"[tiab]`; the fallback
regex requires TRAPS to appear *without* that phrase anywhere in the text (an
anchored `^(?=.*\bTRAPS\b)(?!.*extracellular traps)` — the anchor matters, since
an unanchored negative lookahead lets `re.search` retry from a later position and
the exclusion evaporates the moment the disqualifying phrase is only spelled out
once and referred to as "traps" or "NETs" afterward, which is normal writing
style). `CAPS` has the opposite problem — it's ambiguous even *within*
rheumatology, meaning either Cryopyrin-Associated Periodic Syndrome or
Catastrophic Antiphospholipid Syndrome (PMID 42559394, an SLE case correctly
classified as SLE despite using "CAPS" for the latter). The fallback regex
requires "cryopyrin" nearby before accepting a bare CAPS match.

**Records without an abstract are excluded (owner, 2026-12-07).** `_parse_article`
returns `None` when PubMed has no abstract text. These are nearly all letters, clinical
images, short comment pieces and editorials, and there is nothing to label from. The
rule is deliberately not logged in `excluded.json`: if PubMed adds an abstract later,
a later window can still pick the paper up. The same day, 314 such records were removed
from the library (222 cases/images, 72 observational letters, 9 guidelines, 8 short
pieces, 3 RCT letters). That includes a few guidelines published without an abstract,
e.g. the 2026 BSR guideline on systemic autoimmune rheumatic disease (43039021) and the
2025 BSR ANCA recommendations (40845173). **Guidelines are exempt** (owner, the same
day): a record whose `evidence_type` is `Guideline/consensus` is kept without an
abstract, and the 9 removed guidelines were put back.

**Comments and correspondence are excluded, not classified.** A `Comment` on
someone else's article, or a `Letter` that opens "Comment on:" / "Correspondence
on:" / "Reply to:" / "Response to:", is secondary literature about another paper —
it was never evidence in its own right, however the finding query happened to tag
it. `EXCLUDE_TYPES` in `fetch_pubmed.py` drops any hit whose `PublicationType`
includes `Comment`; `COMMENT_TITLE` drops the title-pattern cases PubMed's
structured fields don't otherwise flag. `Editorial` alone is *not* excluded — a
society sometimes publishes its own recommendations in that format (e.g. PMID
41652650, the Qazaq College of Rheumatology's guidance), which is real content.
Since 2026-12-07 `COMMENT_TITLE` also catches titles opening "Letter to (the
editor)", "Authors' reply" and "In reply": over 26 weeks, 12 of the 25 such titles
in the disease queries matched, all letters, and three had reached the library
because PubMed had not yet tagged them `Comment` (43144500, 43035220, 42891899 —
removed, with two older `RE:`/`Response to,` letters that predated the pattern).
Known gap: a critique with neither a recognisable title nor a `Comment` tag (e.g.
PMID 42170841, "'More guidelines than rules': reconsidering key gaps...") slips
through and needs manual removal — there's no PubMed field to catch it by.

**An abbreviation and a comma were enough to get two comment letters through.**
`COMMENT_TITLE` listed four opening phrases and allowed only a colon or a space
after them. The 2026-11-09 run met both halves of one exchange in J Am Acad
Dermatol: the critique titled "RE: Hydroxychloroquine Use and 5-Year
Cardiometabolic Profile..." (42977166), which no listed phrase covers, and the
authors' answer titled `Response to, "RE: ..."` (42977168), which the "response
to" arm missed because a comma followed it. Both are now matched (`[:,\s]`, plus
a bare `^re\s*:`), and both additions were measured against the 24-month library
first: they match those two records and nothing else. Note what the measurement
protects — the only other title beginning "Response" is "Response of
ultrasound-assessed synovitis to baricitinib" (42025496), a real paper, and it
survives because the pattern requires "response **to**".

Query strings and evidence-type filters live in `fetch_pubmed.py`
(`DISEASE_QUERIES`, `EVIDENCE_FILTERS`) — edit there, not here, to keep one source of truth.

**A rate-limited request is retried, because one 429 used to cost the whole
sweep.** NCBI answers a tripped rate limit with `429` rather than queueing, and
nothing caught it: the 2026-10-12 run died on query 2 of 60 and the run had to be
restarted by hand. `_get()` now wraps every E-utilities call with exponential
backoff (2s doubling to a 60s cap, six attempts, honouring a numeric
`Retry-After`) over `429` and the 5xx/dropped-connection failures a 60-query run
meets occasionally. A non-retryable error — a malformed query, say — still raises
on the first attempt rather than being retried six times. It is transport only:
nothing in it reads or rewrites a payload, so the parsers see exactly what they
saw before.

The limit counts **per IP**, and this routine shares its egress address with
whatever else its container is doing, which is why pacing at the published 3
req/sec was not in fact safe. `REQUEST_DELAY` keeps a little headroom (0.40s)
instead. Setting `PUBMED_API_KEY` (free from an NCBI account's "API Key
Management" panel) raises the ceiling to 10 req/sec and drops the delay to 0.12s,
cutting the sweep from ~30s of deliberate waiting to ~8s; it is optional and the
routine runs without it exactly as it always has. Same env-var discipline as
`PUBMED_CONTACT_EMAIL` — never hardcoded, so it stays out of a public repo.

Evidence types (5), by stored key: RCT, Guideline/consensus, Evidence synthesis,
Observational, Clinical case/survey. The viewer relabels these for display
(`EVIDENCE_LABEL` for the tabs, `EVIDENCE_BADGE` for the shorter on-card chip, both
in `docs/index.html`) — notably Evidence synthesis reads "Meta/reviews". The keys
are what lives in the data; don't rename them there.

**An article is normally found by several queries.** `fetch_all_hits` searches
first and fetches second: phase 1 records *every* evidence query that returned each
PMID, phase 2 fetches each PMID once. So a hit is stored once, and when the queries
disagree the most specific match wins (`most_specific_type`) rather than whichever
query the loop reached first. Disease queries overlapping doesn't matter — the
disease groups are assigned afterwards by reading the article, not by which query
found it.

**Which query found a hit does not decide its type.** The `[tiab]` clauses in
`EVIDENCE_FILTERS` are deliberately loose — a systematic review that merely mentions
"randomized controlled trial" in its abstract is returned by the RCT query — and
`fetch_all_hits` dedups first-wins, so that label would stick. `classify_evidence_type()`
therefore derives the type from PubMed's own `PublicationType`, most specific first
(`EVIDENCE_PRECEDENCE`: Guideline → Evidence synthesis (Systematic Review/Meta-Analysis)
→ RCT → Observational → Case → Evidence synthesis again, this time for a bare `Review`).
The finding query is only the fallback, used when a record carries none of those tags —
common for ahead-of-print records not yet MeSH-indexed.

**A bare `Review` (narrative, not systematic) sits last in `EVIDENCE_PRECEDENCE`, on
purpose.** PubMed commonly tags a "case report and review of the literature" with both
`Case Reports` and `Review` — that's a case report, so the more specific tag has to win;
`Review` only decides when nothing more specific applies. Skipping `Review` entirely
isn't safe either: it was the gap that let PMID 42598105 (an obesity/diabetes review
PubMed itself calls a plain `Review`, no other type) fall back to the finding query,
which had matched it via the RCT filter's `[tiab]` clause — its abstract's one mention
of "randomized controlled trial" was actually *"no completed RCT... has yet validated
it"*, the opposite of being one. A phrase search can't tell a claim from its negation.

**A trial protocol/feasibility/pilot paper describes a trial that hasn't produced
results yet — a plan to generate evidence, not evidence itself — so it's excluded,
not classified.** `PROTOCOL_TITLE` in `fetch_pubmed.py` matches titles containing
"feasibility study/trial", "study protocol", "protocol for", "pilot study/trial", or
"rationale and design". PubMed rarely tags these with any decisive `PublicationType`,
so nothing previously stopped the RCT query's `[tiab]` clause — which fires on the
mere phrase, future tense included — from mislabelling them as completed RCTs, e.g.
PMID 42592900, a gout self-management app whose abstract says it tests "the overall
feasibility of a **future** randomized controlled trial." When the actual trial is
later published with results, that record arrives on its own merits; this only
excludes the preparatory paper.

**A trial's design paper is still a protocol, whatever it calls itself.**
`PROTOCOL_TITLE` matched "study protocol" and "rationale and design" but not
"study design of", so PMID 42991098 — "VERANDA-SSc: study design of a phase III,
randomised, placebo-controlled trial", whose abstract says the trial "will
investigate" — arrived as a completed RCT. The clause now reads `study design
(of|and)`, and the shape of that choice is the point: a bare `study design`
matches the same single record over the library, so the required preposition
costs no recall while keeping meta-research *about* study design out. The
obvious neighbour `trial design` was measured and **rejected** — the only record
it matches is PMID 42785113, "Consensus recommendations for optimal trial design
and reporting of core domains in urate-lowering trials", a real consensus paper
it would have thrown away. Measure the neighbour before adding it.

**A veterinary journal doesn't publish human rheumatology, and the queries reach
into them constantly.** "Canis lupus" is a lupus match; blackleg in cattle and
masticatory muscle myositis in a dog are myositis matches. The 2026-11-09 run
hand-flagged seven in one sweep — a wolf's faecal microbiome (42983427), a canine
forensic autopsy (42939154), clostridial myonecrosis in cattle (42983528),
Sarcocystis in a dog (42965615), canine blepharitis (42928512), FDG-PET in a
septic dog (42960181), an erysipelas outbreak in pheasants (42937681) — which is
exactly the signal below to write a rule instead of re-flagging the shape every
week. `VET_JOURNAL` in `fetch_pubmed.py` therefore drops a record by its journal's
ISO abbreviation (`vet`, `veterin…`, `animal(s)`, `avian`, `equine`, each
`\b`-anchored so "Veterans" and longer words don't match). Measured over the
24-month library it drops 11 records of 2446 and **all 11 had already been
flagged off-topic by hand** — so unlike `is_ossificans_only` this one needs no
rheumatic-subject gate: there is no human rheumatology paper in Can Vet J to
protect. It also closes the veterinary part of the preclinical-noise gap noted
above; an animal study in a *human* journal still only gets a flag.

**A title asserting what the article is outranks the finding-query fallback.**
`TITLE_ASSERTS_SYNTHESIS` catches titles ending "...: a systematic review" / "...: a
meta-analysis" — e.g. PMID 42228337, "Split vs. single-dose oral methotrexate in
rheumatoid arthritis: a meta-analysis", whose abstract's RCT-flavoured wording had
outvoted its own title. Only applies when `PublicationType` carries no decisive tag;
PubMed's own type still wins whenever both exist and disagree.

**A finding query that names only one phrasing finds only one phrasing.** The RCT
filter used to read `("Randomized Controlled Trial"[pt] OR "randomized controlled
trial"[tiab])`, and during the week an article actually appears that `[pt]` arm is
dead: MeSH indexing lands weeks after the Entrez date, so every ahead-of-print trial
rests on the `[tiab]` phrase alone. JAMA house style is "a randomized **clinical**
trial", which never contains that string, so PMID 42734930 — an IVIG-in-myositis
trial in JAMA Neurology — was never fetched at all, along with ~a dozen other real
trials over six months (two in Ann Rheum Dis / Lancet Rheumatology) and everything
written with British "-ised". The clause now spells out the four phrasings. This is
the mirror image of the PMID 42598105 problem above — there a loose phrase let a
non-trial in, here a tight one kept real trials out — and the asymmetry is the
point: a mistyped record is corrected downstream by `classify_evidence_type`, the
AI sanity-check and `refresh_pending_types`, but a record that was never fetched is
invisible to all three. Prefer recall in the finding query, precision afterwards.

Naming four phrasings only moved the wall — "randomised, double-blind,
placebo-controlled trial" contains none of them — so three more clauses describe a
trial by its *design* rather than its name: `"randomly assigned"`, `"double-blind"`,
`"placebo-controlled"`. They are loose on purpose (a review discussing trials trips
"double-blind" too) and cost about two extra records a week to review.

**The price of that looseness is animal studies**, a noise class the narrow clause
never let through: "rats were randomly assigned to four groups" is a phrasing match
like any other. Thirteen of the 47 records in the second backfill round were
preclinical — mouse and rat models, one veterinary trial in dogs, one on goslings —
and they are flagged, not dropped, because no deterministic rule covers them yet. A
title-only regex in the `PROTOCOL_TITLE` mould ("in rats", "in mice", "mouse/murine
model", "in dogs") would catch about half; the rest only say so in the abstract.
When this recurs, that's the rule to write.

**Myositis ossificans is not myositis, and that collision has now earned its own
rule.** Myositis ossificans is heterotopic bone inside a muscle — an orthopaedic
lesion sharing one word with inflammatory myopathy and nothing else. It arrived
three times in the 2026-10-12 run alone (PMIDs 42851920, 42851928, 42859843),
each hand-flagged with the same reason, which is exactly the signal above to stop
re-flagging and write the rule. `OSSIFICANS_TITLE` in `fetch_pubmed.py` therefore
drops a record whose title names the entity under any of its names: `myositis
ossificans`, `fibrodysplasia ossificans` (the genetic bone disease once called
myositis ossificans progressiva), or bare `heterotopic ossification`.

**The route in is PubMed's `[tiab]`, which covers author keywords too.** That is
worth knowing before trusting any `[tiab]` clause to mean "title or abstract":
the IIM query's `"myositis"[tiab]` matched PMID 42699877 (pelvic heterotopic
ossification) on the phrase "myositis ossificans traumatica" sitting in its
*keyword list*, with neither word in its title or abstract. PMID 42809642
(radioulnar synostosis after an ulna fracture) came in the same way on a bare
`myositis` keyword, and that one the rule does **not** catch — a bare-keyword
match carries no phrase to key on, and dropping on `myositis` in a keyword list
would take real papers with it. It stays a flag case.

**The drop is gated on the record having no other reason to be here.**
"Heterotopic ossification after hip arthroplasty in ankylosing spondylitis" is a
real paper shape and belongs under PsA/SpA, so `is_ossificans_only()` strikes the
ossification phrases out of title + keywords + abstract and asks whether any
rheumatic subject survives (`RHEUM_SUBJECT`); only a record left with nothing is
dropped. Same shape as the `TRAPS` fix above — a positive context requirement,
not a NOT list. Two things about that gate are worth keeping in mind:

- **The exclusion is at parse time, not in the query**, deliberately. A
  `NOT "myositis ossificans"[tiab]` clause would also lose a real dermatomyositis
  paper that merely lists it as a differential, and per the asymmetry above a
  record never fetched is invisible to every later correction.
- **`myositis` in `RHEUM_SUBJECT` is deliberately unanchored at the front**, so it
  also matches dermato- and polymyositis. An anchored `\bmyositis\b` does not, and
  with it the gate dropped "Myositis ossificans mimicking a flare of juvenile
  dermatomyositis" — caught by a test, not by a run. The same trap as the `TRAPS`
  anchor, from the other direction: there the anchor was load-bearing, here it was
  the bug.

Measured over the 24-month library: drops 4 of 1926 records, all four already
hand-flagged off-topic, no record dropped that wasn't. The gate itself never had
to save a record in that window, so it is insurance against the shape rather than
a measured save.

Each record stores its `publication_types` so this stays auditable without re-fetching.

### Four search paths (since 2026-12-07)
The owner's decision after the recall audit below: in the journals that matter, AI
reads everything relevant instead of only what an evidence filter lets through;
everywhere else the filters stay, with the audit's fixes. `fetch_all_hits()` now
runs four paths, and marks each hit with the ones that found it (`found_by`):

| path | what | journals |
|---|---|---|
| `evidence` | disease query AND evidence filter, by Entrez date (the old sweep) | all |
| `late-indexed` | disease query AND the `[pt]` clauses (`PT_CLAUSES`), **by MeSH date** | all |
| `any-type` | disease query alone, any article type | kept only for tier ≤ 3 |
| `full-journal` | every article, no disease query | `FULL_JOURNALS` = the tier-2 list |

- Tier 2 ("Top reumatologi", `TIER2_JOURNALS` — Nat Rev Rheumatol is one of them)
  is read in full. Tier 1 and tier 3 are read whole within the disease queries.
  Tier 3 is not read in full on purpose: BMC Musculoskelet Disord alone would add
  ~15 orthopaedic records a week.
- **Orthopaedic/MSK journals are tier 4, not tier 3** (owner, 2026-12-07):
  `MSK_NOT_RHEUM_JOURNALS` in `fetch_pubmed.py` — BMC Musculoskelet Disord,
  J Back Musculoskelet Rehabil, Musculoskeletal Care — is checked before the tier-3
  regex. Measured share of their output that is rheumatology: 3%, 6% and 10%,
  against 63–99% for the rheumatology journals. As tier 4 they keep the evidence
  filters and lose the `any-type` path. The 10 library records from them were
  re-tiered the same day. Tier 4 keeps the evidence filters — there,
  without them, 28% of a sample was off-topic (see the audit).
- Expected volume: the dry run over the same 8 days as the 2026-12-07 run returned
  266 hits against 124, **131 of them new** (tier 2: 49, tier 3: 51, tier 4: 31 — the
  tier-4 ones all from the late-indexed path). Plan on ~250 hits and ~130 to label a week.
- `_esearch` now POSTs and keeps up to 9999 PMIDs (`ESEARCH_RETMAX`, was 200), so a
  long window can't silently truncate any more.
- `guideline[ti]`/`guidelines[ti]` joined the Guideline filter (+1.3/wk).
- `COMMENT_TITLE` now also drops a title ending in "reply" — the bulk shape of reply
  letters once the top journals are read in full (35 of 35 in tier 2 over 26 weeks;
  no library title ends that way).
- Every hit carries `type_basis`: `pubmed` (a decisive PublicationType), `query` (the
  evidence query that found it) or **`default`** — found only by `any-type` or
  `full-journal`, so its `evidence_type` is the placeholder `UNTYPED_FALLBACK`
  ("Observational"). **The AI step must set the type of every `default` hit** (about
  half of the new ones). `found_by` and `type_basis` are not stored in the library.

### Recall audit, 2026-12-07 — measured; all three fixes applied (1 and 2 as "Four search paths" above, 3 as the backfill below)
Prompted by the toc view (STEP 2b). Window: Entrez date 2026-06-07 to 2026-12-07,
26 weeks; "seven journals" = `fetch_toc.TOC_JOURNALS`. Three separate leaks, in
order of how plainly they are bugs rather than scope:

**1. Late indexing — a bug in the current design.** Every weekly sweep searches by
Entrez date, i.e. the week a record first appears. Several filter clauses are
`[pt]` tags (`"Randomized Controlled Trial"[pt]`, `"Observational Study"[pt]`,
`"Systematic Review"[pt]`, …) that PubMed adds at MeSH indexing, weeks later. A
record that matches only through such a tag is invisible in its own week and is
never searched again. Of six top-journal records lost since regular runs began,
five match only via a `[pt]` tag — among them a phase III RCT of bimekizumab in
PsA (42860055) and an ANCA relapse-risk study in ARD (42772989). Searched by MeSH
date instead (`datetype=mhda`, same window, [pt] clauses only), the 12 weeks
2026-09-14..12-07 return **285 records the library lacks that `_parse_article`
would keep — 24 a week** (tier 2: 33, tier 3: 63, tier 4: 189), against ~120 a
week added. *Proposed:* a second, `mhda`-dated pass in `fetch_all_hits` over the
`[pt]` clauses; `update_library` dedups, so overlap costs nothing.

**2. The evidence filters miss most clinical research — scope, with a clean fix.**
In the seven journals 787 records matched a disease query; the five evidence
filters caught 261, so 526 were never fetched. A hand-labelled random sample of 90
of the "Journal Article only" ones: 55 clinical evidence (cohorts, registries,
diagnostic accuracy, post hoc trial analyses, the 2026 BSR SARD-ILD guideline),
22 translational/basic, 13 commentary/qualitative. `"Observational"` asks for
`"cohort study"`, `"case-control"` or `registry` — not `cohort`, `retrospective`,
`prospective`, `cross-sectional`, `longitudinal`, `population-based`/`nationwide`,
`real-world`, `post hoc`. Each measured separately (records in the seven
journals' gap | sample clinical/translational/other caught | extra per week,
all journals):

| clause | gap7 | C/T/O | +/wk |
|---|---|---|---|
| `cohort` | 109 | 20/0/0 | 33.5 |
| `retrospective` | 36 | 5/0/0 | 22.2 |
| `prospective` | 45 | 8/0/0 | 20.3 |
| `"cross-sectional"` | 28 | 6/2/0 | 22.4 |
| `longitudinal` | 50 | 9/0/0 | 15.6 |
| `"population-based"`/`nationwide` | 14 | 4/0/0 | 3.8 |
| `"real-world"` | 27 | 6/0/0 | 10.2 |
| `"post hoc"` | 4 | 1/0/0 | 2.2 |
| all eight together | 195 | 35/2/0 | 84.4 |
| `guideline[ti]` (Guideline filter) | 8 | 2/0/0 | 1.3 |
| `"Review"[pt]` (narrative reviews) | 58 | — | 60.9 |

The bundle is near-perfect *inside* rheumatology journals and dirty outside
them: a 60-record sample of its additions beyond the seven journals was 29
clinical, 6 translational, 8 review/commentary and **17 off-topic — every one of
the 17 in tier 4** (pine wilt in insects, a dog smell test via *Canis lupus*, JAK
inhibitors in IBD, rheumatic mitral stenosis). The evidence filter had been
masking the disease queries' false positives. Tier 1–3 alone: 10 clinical,
4 review, 1 translational, 0 off-topic. *Proposed:* the eight design words as one
extra Observational query per disease, **kept only when `journal_tier()` ≤ 3**
— +30/wk (780 of the 2195), recovering 195 of the 526 in the seven journals; and
`guideline[ti]` added to the Guideline filter (+1.3/wk). *Owner's call:*
`"Review"[pt]` restricted the same way, +11.8/wk — narrative reviews; Nat Rev
Rheumatol, a review journal, has none of its last issue in the library.
Translational science stays out under all of these.

**3. The months before regular runs — a one-off backfill.** Entrez dates
2026-06-07..09-13: 2119 records match the current filters, 1000 are in the
library, **1119 are not** (56 of them in the seven journals). `fetch_all_hits()`
can't simply be given a 100-day window: `_esearch` keeps 200 PMIDs per query
(`retmax`) and a busy query reaches ~26 a week, so a long window silently
truncates — the likely reason that stretch is thin. A backfill has to run in
weekly chunks (or page past 200), then go through the normal AI labelling, which
at that size is a session of its own.

Ruled out: the weekly `retmax: 200` is not a weekly leak — the largest single
query over the 8 days to 2026-12-07 returned 26.

Estimated recall of clinical evidence in the seven journals (≈494 records over
the 26 weeks): today ≈38% (186). With fix 2 ≈75%; with fixes 1–3 ≈88%. The
weekly intake would rise from ~120 to ~175 with fixes 1 and 2 (plus ~12 with
narrative reviews).

**What was adopted (owner, 2026-12-07):** fix 1 as the `late-indexed` path; fix 2 not as
the design-word bundle but as the broader `any-type`/`full-journal` paths for tiers 1–3,
which contain it (narrative reviews included); `guideline[ti]` as proposed. The bundle
is deliberately *not* used for tier 4, where it was the noisy part.

**Fix 3 — the backfill, done 2026-12-07 (owner).** All four paths were run over Entrez
dates 2026-06-07..2026-11-29 in 25 weekly chunks (`fetch_all_hits(days=7, end=...)` —
`end` was added for this; a single long window would hit `ESEARCH_RETMAX`). It covered
the weekly runs' weeks too, since those had only ever used the `evidence` path.
3864 PMIDs were new to the library; AI labelled each from its abstract (same rules as
the weekly step, in parallel batches). **3656 added, 208 excluded as translational**
(logged in `excluded.json`), 455 of the additions flagged with `suggest_remove` and
393 flagged for the owner; 10 more fell outside the 24-month retention. The library
went from 3000 to 6646 records. The June–July weeks were thinnest — ~280 new a week,
against ~100 a week for the autumn ones the weekly runs had partly covered.
Their `first_seen` is the week each would have been seen (the chunk's end date,
clamped to the record's date) rather than the run date — the opposite of the rule in
STEP 2 for a recovered missed week, deliberately: 3656 records stamped "new" would have
buried the weekly "nyt siden sidst" view. Flags and exclusions are listed in
`digests/2026-12-07-backfill.md`.

### Translational research and animal studies are out (owner, 2026-12-07)
The library is clinical evidence. Two layers keep basic science out:
- **Animal studies — deterministic, in `fetch_pubmed.py`.** `is_animal_study()`
  drops a record when its MeSH headings include `Animals` without `Humans`, or its
  title names a model organism or animal model (`ANIMAL_TITLE`: mice/mouse/murine,
  rat, rodent, zebrafish, rabbit, porcine, piglet, minipig, collagen-/adjuvant-induced
  arthritis, MRL/lpr, NZB, pristane). Measured on the library: the MeSH rule 19/19
  correct; the title rule 9/9 once made case-sensitive — the case-insensitive
  version caught the RABBIT-SpA registry (PMID 42881477), so the words match only
  lowercase or capitalised, never all-caps. Neither rule writes a log entry: the
  records are simply never fetched, like a preprint.
- **Human translational work — AI, as the label `exclude`.** While labelling, set
  `hit["exclude"] = "<Danish reason>"` on a hit whose endpoint is biology rather than
  diagnosis, prognosis or treatment: cell or tissue mechanisms, transcriptomics or
  single-cell atlases, cytokine/pathway studies, in-vitro work on patient cells,
  biomarker discovery with no clinical endpoint. Keep: biomarker studies with a
  clinical endpoint (diagnostic accuracy, prediction of flare/response/outcome),
  genetic epidemiology and Mendelian randomisation, and trials with mechanistic
  secondary endpoints. When in doubt, don't exclude — flag instead
  (`flagged` without `suggest_remove`), so the owner sees it.
- **`update_library.py` keeps a hit with `exclude` out of the library and logs it** in
  `docs/data/excluded.json` (`{pmid: {title, reason, date}}`). The log is read on every
  run and its PMIDs count as already seen, so an excluded paper is never re-added
  when a later, wider window re-fetches it. To readmit one, delete its entry.
  `update_library()` returns the list as `excluded`.
- **Clean-up, 2026-12-07:** 67 records removed from the library and logged — 44
  translational (judged by hand from a 236-title keyword shortlist; clinical-endpoint
  biomarker studies, RCTs and MR studies were kept), 19 by the MeSH animal rule, 4 by
  the title rule.

**AI review of new hits, each run — the second line of defence.** The deterministic
filters above catch every *known* pattern, but each one was found by hand, after the
fact, from a record that had already reached the library. New failure modes will keep
surfacing. So while AI is already reading each new hit's title and abstract to assign
`disease_groups`, it also:
- **Sets `evidence_type` on every hit with `type_basis: "default"`** — found only by the
  `any-type`/`full-journal` paths, so the stored type is a placeholder, not a judgment.
- **Judges what the full-journal and any-type paths bring that the old sweep never
  did**: editorials, opinion pieces, research highlights and news, reply letters
  that slip past `COMMENT_TITLE` — not evidence, so `flagged` with `suggest_remove`;
  narrative reviews are evidence synthesis and stay. A rheumatology paper about a
  disease outside the twelve groups (osteoarthritis, fibromyalgia, osteoporosis)
  goes to General **flagged but not pre-ticked** — whether
  such topics belong is the owner's call, and if one recurs it is a case for a group.
- **Sanity-checks `evidence_type`** whenever the hit has no decisive `PublicationType`
  (i.e. it rests on the finding-query fallback) — does the abstract actually support
  being an RCT, a synthesis, etc., or does it read like PMID 42592900 or 42228035
  (a claim about trial evidence, not the trial itself)? If AI disagrees, it overrides
  `evidence_type` directly — a label correction, same discipline as `disease_groups`:
  never touching title/authors/abstract. If `PublicationType` *is* decisive, don't
  second-guess it — PubMed's own tag stays authoritative.
- **Flags suspected off-topic or non-evidence hits** that slipped past every
  deterministic filter (an acronym collision nobody's written a regex for yet, a
  critique with no recognisable title pattern like PMID 42170841) — it does not
  drop them itself.

**Where a flag actually surfaces — not just a run log the user can't watch live.**
The routine runs unattended at 06:00 Monday; nobody is there to read a session
transcript or act on it mid-run. A flag is therefore never *only* text in the run's
final report — it's written onto the record itself, as `hit["flagged"] = "<short
reason>"`, which `update_library.py` carries into `docs/data/library.json` (omitted
entirely when there's nothing to flag, not set to `None`). Two places pick it up
from there, both places the user already checks on their own schedule:
- **`docs/index.html`** renders a `⚑ <reason>` line directly on the card, and a
  clickable "⚑ N til gennemsyn" badge in the header (rendered only when `N > 0`)
  that filters the whole page down to just the flagged records.
- **`digests/YYYY-MM-DD.md`** should list this week's flagged items in a short
  "## Til gennemsyn" section (PMID + reason) if any exist, alongside the normal
  per-group listing, so they surface in the file the user already reads weekly.

Flagged records are **not excluded** — they're included under AI's best-guess
classification, same as any other hit, just visibly marked. The flag is a pointer
for the user to look, not a verdict.

**Write the reason in Danish.** It is rendered verbatim on the card (`⚑ <reason>`)
and in the digest, on a Danish-language site, for a reader deciding whether to
clear the flag or remove the article — so it is user-facing text, not a run log.
Keep the house shape: what the paper actually is, then why it's here, separated by
a semicolon, under ~15 words. E.g. `Veterinær retsmedicinsk hundecase; fundet via
'Canis lupus familiaris'`, `Statin-kardiovaskulær kohorte; RA kun justeringsvariabel`.

**Every flag also gets a verdict: unfit, or worth a look.** A flag covers two
different things, and the owner asked for them to be told apart. Set
`hit["suggest_remove"] = True` alongside `flagged` when the record is **unfit
outright**; the viewer then arrives at the flag queue with its "Fjern" box
already ticked (STEP 0). `update_library.py` carries the field only together
with a flag, and omits it rather than writing `False`. Unfit means at least one of:
- **No rheumatic disease is the subject.** A name or acronym collision (`Canis
  lupus`, "traps", lupus vulgaris, lupus miliaris disseminatus faciei, myositis
  ossificans), a veterinary paper, or another specialty's paper in which the
  rheumatological term is incidental.
- **The rheumatic disease is only a comorbidity, a covariate, an exclusion
  criterion or a keyword** — `RA kun justeringsvariabel` is the shape.
- **It isn't evidence:** a comment or reply letter, a protocol or trial-design
  paper, an editorial or opinion piece, a software platform, a bibliometric map.
- **Preclinical only** — healthy-volunteer work, or animal or in-vitro work that
  slipped past both the animal rule and the `exclude` label (which should catch it
  first, see "Translational research and animal studies are out").
- **An eye or skin paper with no systemic rheumatic disease in it** (AMD, dry
  eye, birdshot uveitis, psoriasis without arthritis outcomes, pemphigoid).

**Leave it flagged but unticked** when the record is a genuine mimic or
differential of a rheumatic disease — the IgG4-RD mimics above (Castleman,
Rosai-Dorfman, lymphoma, inflammatory myofibroblastic tumour) and secondary RPF
are the standing examples, alongside infections or drug toxicities presenting as
vasculitis, Behçet or dermatomyositis — or when it is a real scope question for
the owner rather than a clear miss. **When in doubt, leave it unticked:** that
is the old behaviour, and a wrong tick is a one-press removal of something the
owner would have kept.

The field was backfilled on 2026-12-07 across all 363 flags then in the
library: 304 ticked, 59 left for the owner. Records from earlier runs were judged
from the title and the stored flag reason, which already says what the paper is
and why it was found — not from a re-read of every abstract.

**Queue purge, 2026-12-07 (owner).** After the backfill the queue held 1200 flags.
The owner had all of them deleted except a few important records where the doubt is
real. 12 were kept, all RCTs or tier 1–2 papers whose only doubt is format (a letter
without an abstract that may be a research letter) or scope:
42788816 42606943 42641199 42476665 42575540 42603719 42457345 42748952 42679472
42627371 42560698 42778331. The other 1188 were removed from `library.json` and logged
in `excluded.json` with the reason "Fjernet fra gennemsynskøen (ejer, 2026-12-07):
<flag>", so they don't return on a re-fetch. Delete an entry to readmit a record. A
flag the owner had already cleared on the site (`dismissed_flag` in Firestore) could not
be seen from the cloud session, because Firestore is not reachable there. If such a
record is missing, that is why.

**How a flag actually gets resolved: on the site, in one click, immediately.** A
`flagged` field, once set, would otherwise sit on that record forever —
`update_library.py` only ever touches new PMIDs, so nothing revisits it on its
own. Each flagged card shows the flag reason plus two buttons: **Ryd flag**
(`acceptFlag()` in `docs/index.html`, writes `dismissed_flag`) and
**🗑 Fjern artikel** (`deleteRecord()`, writes `hidden`). The full correction form behind "Rettelse"
covers the third case, where the flag should be cleared alongside a
reclassification. All three write to Firestore and take effect at once:
- **Exclude it** — `hidden`, so it drops out of the library everywhere.
- **Reclassify it** — new `disease_groups`/`evidence_type`, flag cleared.
- **Dismiss it** — false alarm; `dismissed_flag`, record otherwise unchanged.

None of this edits `docs/data/library.json`. A manual edit there is still
possible for anything outside that shape, but it isn't the normal path.

If the same shape of problem recurs across several flags, that's the signal to
write a permanent deterministic rule (a new `PROTOCOL_TITLE`-style pattern, a
`TIER`/`EXCLUDE_TYPES` addition, etc.) rather than resolving each one by hand
forever — every fix in this file's history started as exactly that kind of
one-off before becoming a rule.

This only ever runs against **this week's new hits** (dozens, not the full library) —
the existing 797 records were corrected by hand as each fix above landed, and won't be
silently re-touched by a routine run.

**Records settle over time.** `update_library.refresh_pending_types()` re-checks
PubMed each run for records still carrying no decisive type, and upgrades them once
they're indexed. Without it nothing would ever revisit them — `update_library` only
touches new PMIDs. Run it after `update_library()` each week.

Known gap: `EVIDENCE_FILTERS["Evidence synthesis"]` matches on `[pt]` tags only, so
an ahead-of-print systematic review cannot be found by that query at all, and can't
fall back to it either. Such records sit under whichever other query caught them
(often Observational or RCT via their `[tiab]` clauses) until PubMed indexes them and
`refresh_pending_types` corrects them.

## STEP 2 — UPDATE LIBRARY (run update_library.py)
Pass the classified hits into `update_library(new_hits, "docs/data/library.json")`. The script:
- Dedups by PMID against existing records and against `docs/data/excluded.json`
- Leaves out hits carrying `exclude` and appends them to `excluded.json` (STEP 1)
- Prepends new records (newest first)
- Drops records >24 months old
- Stamps `first_seen` (the run date) on every new record, and backfills it on any
  older record that predates the field, using `min(date, run date)`. This is the
  field behind "nyt siden sidst" in the viewer, and a publication date cannot
  stand in for it: one weekly sweep returns articles dated weeks apart. The clamp
  matters because journals post-date issues — an unclamped record would sit
  permanently ahead of every "seen" marker and read as new for ever.
- Drops `time_bucket` from any record still carrying it. It was recomputed every
  run and read by nothing.
- Writes `docs/data/library.json` as `{"generated_at": "YYYY-MM-DD", "records": [...]}`.
  `generated_at` is the run date — that's what the viewer shows as "Sidst opdateret",
  deliberately *not* the newest record's publication date (journals post-date issues,
  so that would read as a future date).

## STEP 2b — TABLES OF CONTENTS (run fetch_toc.py)
`fetch_toc.update_toc("docs/data/toc.json")` refreshes "Seneste numre": the latest
issue of each journal in `TOC_JOURNALS` (Ann Rheum Dis, Arthritis Rheumatol, Lancet
Rheumatol, Nat Rev Rheumatol, Rheumatology (Oxford), Arthritis Care Res, RMD Open).
Deterministic end to end; titles, authors and abstracts verbatim. It returns one
line per journal for the report.

- **"Latest" is PubMed's own volume/issue fields**, read with esummary over the
  journal's records dated 200 days back to 120 ahead (ahead, because a January
  issue printed in December carries a January date). Supplements are left out —
  J Rheumatol's "Suppl 2" sorted above its December issue.
- **An issue PubMed is still filling is skipped for the previous one**: the newest
  issue counts once it holds at least half the median of the three before it. On
  2026-12-07 Rheumatology (Oxford) 65(12) held 13 records against 52–79 for its
  predecessors, so 65(11) was shown. The report says when this happens.
- **Only journals with real issues can be on the list.** PubMed has no issue at
  all for Semin Arthritis Rheum, and Arthritis Res Ther files a whole year as issue
  1. J Rheumatol and Scand J Rheumatol were checked and would work.
- **The whole issue is kept** — editorials, letters, corrections — unlike the
  library. Each article gets a `section` key from its PubMed type (Editorial,
  Guideline, Review, Article, Correspondence, Correction; the viewer relabels them
  in Danish). A "Comment on:"-style title (`COMMENT_TITLE`) is read first, because
  Rheumatology (Oxford) tags its comment letters Comment + Editorial. "Article" is
  deliberately not "original research": plain "Journal Article" also covers
  comments, profiles and research highlights. Within a section, page or article
  number order; Rheumatology (Oxford) has neither, so PMID order stands in.
- **A journal that fails keeps last week's entry** rather than vanishing, and the
  report line says so.

**The "I biblioteket" chip is how the library's recall gap was found** — 29 of 175
research articles in these seven issues were in the library on 2026-12-07. The
measured causes and the proposed fixes are in STEP 1, "Recall audit, 2026-12-07".

## STEP 3 — VIEWER (static, no regeneration)
`docs/index.html` + `docs/assets/style.css` read `docs/data/library.json` at load time via fetch
(cache-busted). Layout:
- Left sidebar: evidence-type tabs, led by **"RCT + retningslinjer"** and then
  **"Alt"**, each with a live count. Abbreviated to "RCT + retn." below 820px,
  where the sidebar becomes a horizontally scrolling row and the long label would
  push every other type off screen.
- Disease-group **checkbox chips** across the top, led by **"Alle"**, with the
  tier chips as a second row beneath them. Both rows are in one sticky box, so
  the tier filter stays reachable while you scroll instead of leaving as soon as
  you start reading.
  - The groups are independent, not a tab strip: any combination can be on, and
    a record cross-listed under two selected groups still appears once. "Alle"
    is the all-on state rather than a twelfth group — it ticks every chip, or
    clears them all when they are already ticked. With none selected the panel
    reads "Vælg mindst én sygdomsgruppe."
  - Every chip is always drawn, even at a count of zero: one that disappeared
    when its count ran out would be one you had ticked and could no longer
    untick. They carry no counts — twelve numbered chips wrap to another line of
    pinned chrome, and the tier row below already has them.
  - Both rows mark selection with a **checkbox, ticked or empty**, not colour
    alone. The four tier chips each carry a different colour, so there was
    nothing to compare one against; the box says it outright and doesn't change
    width when it flips. A real `<input type="checkbox">` sits behind each chip
    for keyboard and screen readers.
  - On a phone each row is a single horizontally scrolling line, like the
    evidence rail above them. Wrapping all three would put 43% of the screen
    under pinned chrome before a word was read.
- The run date sits at the foot of the left rail rather than in the header: it is
  the one thing in the top bar that isn't a control, and the corner it occupied
  is worth more to the search field. The rail as a whole is the sticky element
  now, so the date travels with the evidence tabs.
- **Sign-in sits under the run date**, styled as a footnote rather than a badge.
  Only one person ever signs in — it is how the owner reaches the review queue,
  and nobody else has a reason to — so it does not belong among four badges
  everyone uses. On a phone the date is dropped but sign-in is not (it is the
  owner's only way in, and the phone is where they read), and there is no left
  column there to sit at the foot of, so it swaps to a second slot in the header
  — right-aligned on the wordmark's own line, above the badges. Two
  `.auth-slot` elements, one control: `renderAuthBanner()` fills both and CSS
  shows exactly one per width. Anything selecting the button has to allow for
  the hidden twin.
- **The "✦ N nye" badge is desktop-only.** Three badges plus sign-in needed
  362px of a 342px line. It is the one that gives: the flag badge is work
  waiting and "Mine valgte" is what someone put there on purpose, where a
  backlog of new records is a nice-to-have — and it is read on a desktop anyway.
  Note that `⚑ N til gennemsyn` is *not* owner-only; every reader sees it. Only
  `✎ N rettet` is gated on `isOwner()`.
- The starred-articles badge reads **"Mine valgte"**, and keeps that label on a
  phone where the other badges shed their prose: "☆ (0)" alone doesn't say what
  it opens, and unlike ✦ and ⚑ the star badge has no count to carry the meaning.
  Its label is `.banner-label` rather than `.banner-long` for that reason; the
  "— vis alle" suffix is still `.banner-long` and still goes. The ★ glyph, the
  card button and `STAR_STORAGE_KEY` are unchanged — renaming the storage key
  would orphan every star already set.
- Default view is **RCT + retningslinjer × Alle, tiers 1–3**. The reasoning, from
  the numbers: a run month holds ~315 records of which ~13 are trials or
  guidelines, and tier 4 alone is 633 of 1020 records. Opening on the whole
  library buried what most readers came for and made the page 361 phone screens
  tall. "Alt" and the "Øvrige" chip sit right there with their counts, so the
  full library is one tap away.
- **The page says when it has gone stale.** `renderStaleBanner()` draws a bar
  under the header once `generated_at` is `STALE_AFTER_DAYS` (10) or more behind
  today. This exists because of 2026-10-26: that run succeeded and committed, but
  to a branch that never reached `master`, so the site served a two-week-old
  library and a failed run looked exactly like a quiet week.
- **`library.json` is fetched for revalidation, not re-download** —
  `fetch("data/library.json", {cache: "no-cache"})`. It used to carry
  `?t=Date.now()` with `cache: "no-store"`, which made every visit a new URL and
  a fresh 5.4 MB. `no-cache` still checks the server every load; GitHub Pages
  answers 304 when nothing changed, so the file only crosses the wire after a
  new run. Do not "fix" this back to `no-store`.
- **Search is debounced by 150 ms.** Each keystroke re-filtered every record —
  641 ms a key on a throttled phone.
- All three pseudo-values are viewer-only (`TOP_EVIDENCE` / `ALL_EVIDENCE` /
  `ALL_GROUP` in `docs/index.html`), never stored, so they stay out of
  `DISEASE_ORDER`, out of `disease_groups`, and out of the digests.
- **Adding a group has to carry the readers who already have filters saved.**
  The chip row, the correction form and the digest sections all come off
  `DISEASE_ORDER`, so a new group needs one entry there and one in
  `DISEASE_LABEL` — but `restoreFilters()` reads a *stored* selection, and a
  reader who had all eleven groups ticked would have had the twelfth silently
  off, i.e. the new group hidden from everyone who had ever used the page.
  `saveFilters()` therefore records `allGroups` alongside the list, and a
  selection stored before that field existed counts as all-on when it holds
  every group except the ones in `GROUPS_ADDED_SINCE`. Entries can be dropped
  from that list once no stored selection predates them.
- `DISEASE_LABEL` is display only — `Autoinflammatory` reads as
  "Autoinflammation" on the page while the stored key, the regexes in
  `update_library.py`, and the digests keep the original spelling.
- `DISEASE_ORDER` puts **General last**: it is the catch-all the classifier
  falls back to when nothing more specific fits, so it belongs at the end of
  the list rather than wedged between Crystal and SLE. The order drives the
  group chips, the correction form's checkboxes, and the weekly digest's
  section order — all three move together.
- Tier filter: T1–T4 checkboxes, T4 off by default, each showing its count within
  **every** other active filter — disease groups included. Counts used to leave
  `inDisease` out of their predicate, so picking one group dropped the list from
  253 cards to 39 while every chip kept its old number. Applies to everything —
  tab counts and which disease tabs appear follow it, so a count never promises
  items the filter is hiding. With every tier unchecked the panel reads
  "Vælg mindst én tidsskrifttype."
- **Guidelines are exempt from the tier filter** (`inTier()` in
  `docs/index.html`). A guideline is worth reading wherever it was printed, and
  the tier grades the journal, not the document: *Kidney Int* sits at tier 9 and
  *BMJ Open* at tier 10, so 30 of 97 guidelines were hidden from a default view
  named "RCT + retningslinjer". The tier chips still govern everything else, and
  the row says so under its label — though that label is hidden below 820px, so
  on a phone the exemption is silent.
- **Search** over PMID, title, journal, authors, keywords and abstract text;
  every term must match, so more words narrow. PMID is in there so an identifier
  copied out of a reference list, or off the card itself, finds its article —
  it was the one thing on the page the search couldn't match. The placeholder
  still reads "Søg i titel, nøgleord…": naming PMID as well needs 182px of the
  170px the field has, and a truncated hint reads as broken. It composes with the filters rather than
  overriding them, but because the page opens narrowed, any hits the filters are
  holding back are counted above the results with a button that releases them.
  The input sits in the header — top-right on a wide screen, a full-width row of
  its own on a phone — and outside anything `refresh()` rewrites, since that
  happens on every keystroke and would take the focus with it.
- **"✦ N nye"** in the header: records whose `first_seen` is later than the last
  run this reader has looked at. Two localStorage keys, because a badge that
  clears the moment you open it is no use — opening the view records the run as
  pending, and the next load promotes it. So the badge holds for the whole visit
  and is gone the next time, unless a new run has landed.
  - On a first visit there is nothing stored to compare against. Comparing
    against this run leaves the badge silent until you have been here twice,
    which is close to not shipping it; comparing against nothing calls all
    1100-odd records new. So the opening basis is the run *before* this one —
    what's new is the latest weekly batch. `previousRun()` takes the largest
    `first_seen` strictly below the run date, which lands exactly on that batch
    because nothing can be stamped later than the run that fetched it.
- **Filters are not remembered** (owner, 2026-12-08). Every visit and every reload
  starts from the defaults: RCT + retningslinjer, all groups, tiers 1–3, empty search.
  They used to be stored in localStorage, and a forgotten "Top medicin only" made the
  owner think there were 3 myositis RCTs in a year rather than 10. The rail's counts
  also show the count with every journal type in parentheses when the tier filter
  hides records, e.g. "3 (10)". Stars and the "nye" marker are still stored.
- Within each disease × evidence-type combo: one collapsible section per calendar
  month, newest first, each with a count, at the same font size as the disease tabs.
  Enough leading sections are open to hold the newest `LEAD_ARTICLES` (5)
  articles, recounted on every filter change — usually just the top one; six
  were open once, which is what made the default view 361 screens tall. The
  rule earns its keep in a narrow group, where the newest month can hold a
  single article and the rest of the latest would otherwise sit behind a
  collapsed header: IIM currently needs four sections to reach five articles,
  where RA needs one. Abstracts stay closed throughout — the card is what has
  to be visible, not the whole paper.
  - The section for the run's own month is labelled "Seneste måned"; every other
    section carries month + year ("Juli 2026"). A sparse combo whose newest items
    are months old therefore opens on a dated section, not on "Seneste måned".
  - Records post-dated past the run month (journals publish issues ahead) are
    folded into the "Seneste måned" section rather than sorting above it.
- **Keyboard and screen reader.** The evidence rail is a `<button>`, not a div
  with an `onclick`; it was the primary navigation and was unreachable without a
  mouse. Every filter row is redrawn by `innerHTML` on each refresh, which threw
  focus away, so each control carries a `data-focus-key` and `refresh()` puts
  focus back on the equivalent control afterwards. `#result-status` is an
  `aria-live` region announcing how many articles the current filters show.
- **Phone layout.** Below 820px the card sheds its keyword chips (still searchable,
  still on the desktop card) and its padding drops a step. A card was 468px of an
  844px screen; it is 283px now, which is 3 cards a screen instead of 1.8.
- Records with no abstract text at all — 86 of them — show "Intet abstract"
  instead of a toggle that opened onto empty space.

- Each item, in order: title + tier badge (T1–T4, color-coded, sort-only — no
  explanation shown to user); reference line (authors as "Name" when first and last
  author match, otherwise "First...Last"; journal in bold; date; PMID link); PubMed
  a chip row — the article's evidence type first (short form via `EVIDENCE_BADGE`:
  RCT / Retningslinje / Meta/review / Observationel / Case, in plum, the one accent
  the tier badges don't use), then its PubMed keywords; then the collapsible abstract,
  rendered as labeled paragraphs (not flattened text). The chip row sits above the
  toggle so it stays visible while the abstract is collapsed.
- Empty combo: "Ingen nye."
- **"Reumablade – seneste numre"** is one of two view tabs beside the wordmark,
  next to **Bibliotek** (since 2026-12-08). Leaders, correspondence and corrections
  are left out of `toc.json` (`DROPPED_SECTIONS` in `fetch_toc.py`), as is any entry
  without an abstract (owner, 2026-12-08), guidelines excepted as in the library. An issue's
  count excludes them. It used to sit in the rail under the evidence
  types, where it read as one more filter. It loads `data/toc.json` on first use
  only, ~400 KB of abstracts that most readers never open. The view hides every
  library filter: the evidence types, the group and tier rows and the search box.
  "Bibliotek" is the way back. The rail lists the journals in place of the evidence
  types, with each issue's count. Clicking one shows that issue, so there is nothing to
  fold open. The choice is not remembered; a reload starts at the first journal. Above the issue: name, volume,
  issue, month and count. Below that, one run of cards with no section headings (owner,
  2026-12-08), in section order (guidelines, reviews, articles) and then page order. Each entry is a
  card like the library's, with authors, pages, PMID, an abstract toggle and an
  "I biblioteket" chip giving the evidence type when the article is in the library.

No AI involvement in this step — it's pure JS reading JSON.

## STEP 4 — MARKDOWN ARCHIVE (optional, weekly audit trail)
This week's new items only, same grouping logic.
Format: `**{title}** -- {first_author}...{last_author}, {journal} [T{tier}], PMID {pmid}`

If any of this week's hits carry a `flagged` reason (see Step 1), open with a
"## Til gennemsyn" section listing them — `**{title}** -- {flagged reason}, PMID
{pmid}` — before the normal per-group listing, sorted by title. Omit the section
entirely when nothing was flagged.

If anything was excluded this run (`update_library()`'s `excluded`, i.e. the
`excluded.json` entries dated today), close with a "## Frasorteret" section —
`**{title}** -- {reason}, PMID {pmid}` — so a wrong exclusion is visible and can be
undone by deleting its entry. Omit it when nothing was excluded.

**The separator inside a line is ` -- `, two hyphens, not an em dash.** Every
digest since 2026-09-14 is written that way and a reader greps across them; the
em dash appears only in the `# Weekly Digest — YYYY-MM-DD` heading. (This file
said `—` in both places until 2026-11-10, against ten files that didn't.)

Commit to `digests/YYYY-MM-DD.md`.

## STEP 5 — DELIVER (commit, push, PR, merge)
**The run is not finished when it pushes. It is finished when the change is on
the default branch (`master` — there is no `main`).** A cloud session may only
push to its own `claude/*` branch, so every week arrives as a pull request, and
a pull request nobody merges is a week that silently never happened: that is how
the 2026-11-02 run was lost (#28, opened 04:16, still open a week later) while
its session reported success and its branch held all 135 records.

So the last step of the run, in order, and it is pre-approved — no confirmation
needed for any of it. The owner has extended that to every pull request Claude
opens in this repo, not just the weekly one (2026-12-07): open it, then merge it
to `master`. `.claude/settings.json` carries the matching allow rule for the
merge call (`gh api -X PUT repos/jesperlindhardsen/rheum-digest/pulls/<n>/merge`),
so the session doesn't stop to ask. A stylesheet change still needs its
`style.css?v=` cache key bumped in `docs/index.html`, or the merge reaches
nobody's browser (#39 shipped without it; #40 fixed it):
1. Commit `docs/data/library.json`, `docs/data/excluded.json` (when it changed),
   `docs/data/toc.json` and `digests/YYYY-MM-DD.md`.
2. `git push -u origin <branch>`.
3. Open a pull request against `master` — or find the one the push created
   automatically, which has the commit message as its body, and fill in the real
   description rather than opening a second one.
4. **Merge it** (a merge commit, as every earlier weekly digest did).
5. Verify by reading `docs/data/library.json` back off `origin/master`:
   `generated_at` is the run date and the new PMIDs are there.

And at the **start** of each run, before fetching: list open pull requests. An
open weekly digest PR from an earlier week means that week never landed —
`days_since_last_run()` already widens the window to re-fetch it, but say so in
the report, and don't try to merge the stale PR afterwards: its `library.json`
conflicts with the one the current run just wrote, and the records are already
recovered. Close it and cherry-pick its `digests/` file if the archive gap
matters.

## Retention
24 months. Older records are pruned automatically by `update_library.py` on every run.

## DONE criteria
`docs/data/library.json` updated **and merged to `master`** (see STEP 5 — a pushed
branch is not done) AND `docs/index.html` unchanged (static, no regen needed) AND
`digests/YYYY-MM-DD.md` committed. Report: records added + total + hit count per
disease group + `refresh_pending_types` numbers + count and PMIDs of anything
flagged this week, split into those marked `suggest_remove` (pre-ticked as unfit)
and those left for the owner to judge, count and PMIDs excluded as translational
(`exclude`), new records per search path (`found_by`), the issue shown per journal from
`update_toc()` (and any it skipped or failed on), and say outright if a window
wider than 8 days was used and why.

## Notes for whoever (AI or human) runs this weekly
- Run order each week: check for an unmerged weekly PR (STEP 5) →
  `fetch_pubmed.fetch_all_hits(days=update_library.days_since_last_run("docs/data/library.json"))`
  → AI assigns `disease_groups` to each hit (reading only, never rewriting
  title/authors/abstract), checks `evidence_type`, and sets `flagged` — plus
  `suggest_remove` on a flag it judges unfit outright, and `exclude` on human
  translational work (STEP 1) →
  `update_library.update_library()` →
  `update_library.refresh_pending_types()` → `fetch_toc.update_toc("docs/data/toc.json")`
  → digest → commit, push, PR, **merge**.
- **Run the scripts with the interpreter `pip` installed into, not whatever `python3`
  resolves to.** In the 2026-10-12 container they were different Pythons — `pip` was
  3.13's while `python3` was a 3.11 on an earlier `PATH` entry — so
  `pip install -r requirements.txt` reported success and `import fetch_pubmed` then
  failed on `No module named 'requests'`, which looks like a broken dependency and is
  not one. `python3 -m pip install -r requirements.txt` ties the two together; failing
  that, `pip --version` prints the version it serves and that is the interpreter to use.
- **In the cloud container `pip install` cannot reach PyPI at all, and that is not a
  problem to solve.** `pypi.org` sits in the container's `no_proxy` list while the
  container has no direct DNS, so the install dies on `Name or service not known`
  before it reads `requirements.txt`. The only requirement is `requests>=2.31`, and
  `python3.13` — the interpreter `pip` itself serves — already has it (2.34.2 in the
  2026-11-09 container). Check with
  `python3.13 -c "import requests; print(requests.__version__)"`, run the whole
  routine under `python3.13`, and report the failed install as satisfied-anyway
  rather than as a broken dependency. Don't disable TLS verification or unset
  `HTTPS_PROXY` chasing it; PubMed itself is reachable through the proxy.
- If PubMed's structured-abstract labels are missing for a record, don't invent them —
  store as a single unlabeled section (`fetch_pubmed.py` already does this automatically).
- Tier is assigned automatically by `fetch_pubmed.journal_tier()` from the journal's
  ISO abbreviation — no manual or AI judgment needed. Stored as 1–4; the viewer names
  them (`TIER_LABEL` in `docs/index.html`):
  - **1 · Top medicin** — `TIER1_JOURNALS`: NEJM, Lancet, JAMA, BMJ, Ann Intern Med,
    Nature Medicine, NEJM Evidence, JAMA Intern Med, JAMA Netw Open, EClinicalMedicine.
    Plus `TIER1_PREFIXES` for the two families whose titles only ever appear with a
    suffix and so can't be matched exactly: the Lancet's regional titles (Lancet Reg
    Health Eur / Am / …) and the JAMA specialty titles. The latter were the same
    oversight twice over — JAMA Intern Med and JAMA Netw Open were listed by hand, so
    JAMA Neurol, JAMA Dermatol, JAMA Cardiol and the rest landed in tier 4, *below* a
    minor rheumatology journal, where the default T1–T3 view hid them outright. Tier
    is a judgment about the journal, not about how close its subject sits to
    rheumatology; the disease queries already decide the latter.
  - **2 · Top reumatologi** — `TIER2_JOURNALS`: Ann Rheum Dis, Arthritis & Rheumatology,
    Lancet Rheumatology, Nat Rev Rheumatol, Rheumatology (Oxford), RMD Open,
    Semin Arthritis Rheum, J Rheumatol, Arthritis Care Res, Arthritis Res Ther.
  - **3 · Reumatologi** — everything else rheumatological. Deliberately *not* a list:
    `RHEUM_JOURNAL` matches the journal name (rheum/reumat/arthrit/lupus/scleroder/
    sjögren/myositis/vasculit/spondyl/musculoskelet/osteoarthr/gout/connective tissue),
    so new rheumatology journals are caught without maintenance. `NON_RHEUM_JOURNAL`
    subtracts radiology/arthroplasty/surgery/orthopaedics — those are neighbouring
    fields, not rheumatology. `TIER3_JOURNALS` holds the ones whose names contain no
    such keyword at all (Joint Bone Spine); expect to add to it occasionally.
  - **4 · Øvrige** — everything else.
  - T4: everything else
