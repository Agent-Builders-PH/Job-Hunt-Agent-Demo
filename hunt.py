"""Job Hunt Agent, the finished command line. You don't need to edit this file.

    python hunt.py                              # hunt: search, read, save, score, rank
    python hunt.py --tailor 1                   # tailor your resume bullets to match number 1
    python hunt.py --tailor 1 --note "lead with the chatbot project"
    python hunt.py --share 1                    # write match 1, its quotes and its proof to one file for the group
    python hunt.py --verify proofs/bituin-labs-junior-ai-engineer.json     # check a proof file or a shared file
    python hunt.py --curate                     # host only: hand the last hunt's real jobs to prover/curate.py

The pipeline, in order:
    wants + resume -> Hunter agent (Claude: search, read, save_job with quotes)
                   -> gate (code: read before save, quotes on the page, duplicates)
                   -> score (code: deal-breakers, fit score)
                   -> proof (code: the three checks on Prismo, then grounding) -> the shortlist
    match N        -> Tailor agent (Claude + schema) -> honesty gate (code) -> out/
Code does the fixed steps; the model does the judgment; a proof is the only thing that can call a job proven.
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from pathlib import Path

from agno.utils import log as agno_log

from job_hunt import cache, chain, ground, honesty, hunter, jobs, profile, proof, score, settings, tools
from job_hunt.jobs import Job
from job_hunt.profile import Resume, Wants
from job_hunt.tailor import Tailored, TailorError, as_markdown, retry_message, tailor, tailor_message

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")  # so ₱ in a quoted line prints on Windows


class _NoKeyNoise(logging.Filter):
    """A wrong or missing key makes Agno log three raw ERROR lines (status 401, the provider error, the
    failed run) before friendly() can say what to fix. Drop just those; every other log line still prints."""
    AUTH = re.compile(r"\b401\b|authentication_error|invalid x-api-key|authentication method", re.I)

    def filter(self, record: logging.LogRecord) -> bool:
        return not (record.levelno >= logging.ERROR and self.AUTH.search(record.getMessage()))


for _log in (agno_log.agent_logger, agno_log.team_logger, agno_log.workflow_logger):
    _log.addFilter(_NoKeyNoise())


@dataclass
class Match:
    """One job on the shortlist."""
    job: Job
    score: int
    reasons: list[str] = field(default_factory=list)
    badge: str = "NO PROOF"                             # step 4 sets it (Phase 3)
    proven: list[str] = field(default_factory=list)     # the fields a proof backs up
    notes: list[str] = field(default_factory=list)      # what the proof check has to say
    unproven: list[str] = field(default_factory=list)   # the fields the proof contradicts; each was marked Unclear
    reason: str = ""                                    # the proof check's own sentence
    registrant: str = ""                                # who registered the posting: 'Bituin Labs (0x7b6a…5491)'
    confirmed_at: str = ""                              # when the employer last confirmed it (UTC, ISO format)
    curated: bool = False                               # the record is the community curator's, not the employer's
    reposts: list[dict] = field(default_factory=list)   # the job's other links: {"url", "badge", "reason"}, and "tx"
    registrant_address: str = ""                        # the registrant's full address, for its explorer page
    registered_tx: str = ""                             # the transaction that registered the record (from the chain)
    confirmed_tx: str = ""                              # the latest one that confirmed it since, when there is one


@dataclass
class Dropped:
    job: Job
    reasons: list[str]


@dataclass
class Outcome:
    status: str                        # ok | empty | todo | error
    reply: str = ""
    wants: Wants | None = None
    shortlist: list[Match] = field(default_factory=list)
    dropped: list[Dropped] = field(default_factory=list)
    rejected: list[Match] = field(default_factory=list)            # step 4 removed these: their proof is REJECTED
    saved: int = 0                     # save_job calls that were accepted
    merged: int = 0                    # of those, duplicates merged into another job
    unread: list[str] = field(default_factory=list)                # live: saved links that were never fetched
    searches: list[str] = field(default_factory=list)
    read: list[str] = field(default_factory=list)                  # the pages the Hunter read
    skipped: list[tuple[str, str]] = field(default_factory=list)   # the pages it could not read, and why
    tools_called: list[str] = field(default_factory=list)
    hunter_reply: str = ""


@dataclass
class TailorOutcome:
    status: str                        # saved | not_saved | error
    reply: str = ""
    match: Match | None = None
    draft: Tailored | None = None
    gate: honesty.GateResult | None = None
    path: Path | None = None
    tries: int = 0


def friendly(error: str) -> str:
    """Turn the errors a beginner is likely to meet into the fix."""
    low = error.lower()
    if "401" in low or "authentication" in low or "api_key" in low or "api key" in low:
        return "Claude can't be reached with the key in .env, or there is none. Paste a working ANTHROPIC_API_KEY into .env."
    if "not enabled" in low:
        return ("Web search or web fetch is switched off for your Claude Console org. "
                f"Ask the admin to turn it on, or stay in cached mode (SEARCH_MODE=cached). Details: {error[:200]}")
    return f"The call to Claude failed: {error[:300]}"


# --------------------------------------------------------------------------- the hunt

def rank(saved: list[Job], resume: Resume, wants: Wants) -> tuple[list[Match], list[Dropped]]:
    """Step 3, all code: drop what breaks a deal-breaker, score the rest, best first."""
    shortlist, dropped = [], []
    for job in saved:
        reasons = score.deal_breakers(job, wants)
        if reasons:
            dropped.append(Dropped(job, reasons))
            continue
        scored = score.fit_score(job, resume, wants)
        if not isinstance(scored, tuple):  # the template before TODO 6
            raise NotImplementedError("TODO 6: return (score, reasons) from fit_score in job_hunt/score.py")
        shortlist.append(Match(job, scored[0], list(scored[1])))
    shortlist.sort(key=lambda m: -m.score)  # a tie keeps the order the jobs were saved in
    return shortlist, dropped


def check_match(m: Match, found: proof.Proof, now: datetime, resume: Resume | None = None,
                wants: Wants | None = None) -> None:
    """Check one match against its proof: the three checks, then grounding. Sets the badge and what goes with it."""
    job = m.job
    result = proof.check(found, job.company, now)
    grounded = ground.Grounded()
    if result.ok:
        grounded = ground.ground(job, found)
        if not (grounded.proven or grounded.unproven) and any(job.claims(name) for name in jobs.GROUNDED_FIELDS):
            raise NotImplementedError("TODO 8: write the loop of ground() in job_hunt/ground.py")  # the template
    m.badge, m.reason, m.curated = proof.badge(result, grounded.unproven), result.reason, result.curated
    m.proven, m.unproven = grounded.proven, grounded.unproven
    if found.record is not None:
        m.registrant = proof.registrant(found.record)
        m.confirmed_at = found.record.confirmed_at.isoformat()
        m.registrant_address = found.record.employer
        m.registered_tx, m.confirmed_tx = transactions(found.record, found.posting_id)
    if grounded.unproven and resume is not None and wants is not None:
        # A downgraded field is Unclear now, so the job is scored again: a misread can't keep its points.
        m.score, m.reasons = score.fit_score(job, resume, wants)
    if result.ok and result.curated:
        # This proof's record is for the link the curator read, and only that one. The employer registered no link at all.
        for link in job.links[1:]:
            m.notes.append(f"the copy on {jobs.host(link)} is not covered by this proof: the curator's record is for "
                           f"the link on {jobs.host(job.url)}")
    elif result.ok:
        # The same job on another link (a repost): did the employer itself register that link too?
        for link in job.links[1:]:
            origin = proof.check_link(job.company, link)
            if not origin.ok:
                label = proof.badge(origin)
                repost = {"url": link, "badge": label, "reason": origin.reason}
                other = registered_elsewhere(job.company, link) if "registered by" in origin.reason else None
                if other is not None and f"registered by {proof.name_of(other.employer)}," in origin.reason:
                    # Another listed employer registered this link, the one the note names: where on chain.
                    repost.update(registrant_address=other.employer,
                                  tx=transactions(other, jobs.posting_id(link))[0])
                m.reposts.append(repost)
                m.notes.append(f"the copy on {jobs.host(link)} is {label}: {origin.reason}")


def transactions(record: chain.Record, posting_id: str) -> tuple[str, str]:
    """The hashes of the transactions behind a record: (the registration, the latest confirmation).

    Read from the registry's log on the chain (or the recorded answers), never from a proof file.
    '' for one that was not found, or when the chain gave no answer: the badge never depends on it.
    """
    history = chain.history(record, posting_id)
    return (history.registered.hash if history.registered else "",
            history.confirmed.hash if history.confirmed else "")


def registered_elsewhere(company: str, url: str) -> chain.Record | None:
    """The record another listed employer holds for this link (a repost), the one the repost note names."""
    posting, own = jobs.posting_id(url), {a.lower() for a in proof.addresses_for(company)}
    for addresses in proof.employers().values():
        for address in addresses:
            if address.lower() not in own:
                record = chain.registered(address, posting).record
                if record is not None:
                    return record
    return None


def made_for_another_profile(wants: Wants) -> bool:
    """Are your wants different from the sample profile the sample proofs were made for?"""
    try:
        sample = profile.load_wants(settings.SAMPLE_WANTS_JSON)
    except profile.ProfileError:
        return False
    return score.profile_vector(wants) != score.profile_vector(sample)


def prove(shortlist: list[Match], resume: Resume, wants: Wants, say=print) -> list[Match]:
    """Step 4, all code: nothing is shown as proven unless its proof checks out (Phase 3).

    For every match that has a proof file (proofs/<job id>.json):
      1. proof.check runs the three checks: the verifier accepts it, the
         employer's own address registered these facts, the record is fresh;
         a real job with no employer on chain may instead rest on the curator's
         record (CURATED PROOF: the curator read it, not "the employer says so");
      2. ground.ground compares each field Claude saved with what the proof
         makes public, marks what doesn't match Unclear, and the job is scored again;
      3. a REJECTED job leaves the list. The rest come back best first.
    A job nobody proved keeps its badge NO PROOF.
    """
    now = chain.now()
    proofs, unanswered, lines = 0, 0, []
    for m in shortlist:
        found = proof.load(m.job)
        if found is None:
            continue
        proofs += 1
        name = f"{m.job.title}, {m.job.company}"
        check_match(m, found, now, resume, wants)
        if m.badge == proof.NOT_CHECKED:
            unanswered += 1          # the reason is on the job's own line
        elif m.badge == proof.REJECTED:
            lines.append(f"removed, REJECTED: {name}. {m.reason}")
        elif m.badge == proof.CURATED:
            lines.append(f"CURATED PROOF, registered by the curator, not by the employer: {name}")
        if m.unproven:
            lines.append(f"marked Unclear, the proof says otherwise: {', '.join(m.unproven)} of {name}")
        if m.proven and made_for_another_profile(wants):
            m.notes.append("this proof shows the job passes the sample profile's deal-breakers, not yours: your "
                           "me/wants.json is different. The posting's facts are proven all the same.")
    if not proofs:
        say("4. Proof (code): no job on this shortlist has a proof file, so every job is NO PROOF")
    else:
        count = f"{proofs} proof{'s' if proofs != 1 else ''}"
        say(f"4. Proof (code): {count} checked {chain.route()}" if not unanswered else
            f"4. Proof (code): {count}, {proofs - unanswered} checked {chain.route()}, {unanswered} not checked")
        if chain.route_note():
            say(f"   {chain.route_note()}")
    for line in lines:
        say(f"   {line}")
    kept = [m for m in shortlist if m.badge != proof.REJECTED]
    kept.sort(key=lambda m: -m.score)  # a tie keeps the order the jobs were in
    return kept


def save_shortlist(shortlist: list[Match]) -> None:
    settings.SHORTLIST_JSON.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps([asdict(m) for m in shortlist], indent=2, ensure_ascii=False)
    settings.SHORTLIST_JSON.write_text(text + "\n", encoding="utf-8")


def load_shortlist() -> list[Match]:
    """The ranked list of the last hunt, so --tailor N means the N you saw."""
    if not settings.SHORTLIST_JSON.exists():
        return []
    rows = json.loads(settings.SHORTLIST_JSON.read_text(encoding="utf-8"))
    known = {f.name for f in fields(Match)} - {"job"}
    return [Match(Job.from_dict(r["job"]), **{k: v for k, v in r.items() if k in known}) for r in rows]


def _trace(out: Outcome, live: bool) -> list[str]:
    """What the Hunter did, one line per search and one for the reads and saves."""
    search, read = ("web_search", "web_fetch") if live else ("search_jobs", "read_posting")
    lines = [f'{search}("{query}")' for query in out.searches]
    lines.append(f"{read} x {len(out.read)}, save_job x {out.tools_called.count('save_job')} "
                 "(every field with its quote)")
    lines += [f"skipped {url}: {why}" for url, why in out.skipped]
    return lines


def _nothing_saved(out: Outcome) -> Outcome:
    """Point template users at the TODO that left the Hunter empty-handed."""
    if out.unread:
        out.status, out.reply = "empty", "Every saved job was dropped: none of their pages was fetched in this run."
    elif tools.save_job is None:
        out.status, out.reply = "todo", "The Hunter has no save_job tool yet: TODO 4 in job_hunt/tools.py."
    elif not [t for t in (hunter.build_hunter().tools or []) if t is not None and t is not tools.save_job]:
        out.status, out.reply = "todo", "The Hunter has no search or read tools yet: TODO 3 in job_hunt/hunter.py."
    else:
        out.status = "empty"
        out.reply = "The Hunter saved no jobs. " + (out.hunter_reply.splitlines()[0][:200] if out.hunter_reply else "")
    return out


def hunt_jobs(say=print) -> Outcome:
    """Search, read, save, score and rank. The command line and the browser page both call this."""
    try:
        resume, wants = profile.load_resume(), profile.load_wants()
    except profile.ProfileError as e:
        return Outcome("error", reply=str(e))
    live = settings.SEARCH_MODE == "live"
    out = Outcome("ok", wants=wants)
    if not settings.USD_TO_PHP:  # asked for before the Hunter runs, so no hunt is paid for and then thrown away
        out.status, out.reply = "error", jobs.RATE_HELP
        return out

    # 1. The Hunter agent searches, reads and saves. What to look at is its judgment.
    say(f"1. Hunter searches and reads job posts ({'live' if live else 'cached'})")
    if live and not (hunter.WEB_SEARCH and hunter.WEB_FETCH):  # the template before TODOs 1 and 2
        out.status, out.reply = "todo", "Live mode needs WEB_SEARCH and WEB_FETCH: TODOs 1 and 2 in job_hunt/hunter.py."
        return out
    jobs.start_run()
    try:
        run = hunter.run_hunter(wants, resume)
    except NotImplementedError as e:  # the template before TODO 3
        out.status, out.reply = "todo", str(e)
        return out
    if hunter.run_error(run):  # no key, a wrong key, or a server tool switched off
        out.status, out.reply = "error", friendly(hunter.run_error(run))
        return out
    out.searches, out.read, out.skipped = hunter.searches(run), hunter.reads(run), hunter.skipped(run)
    out.tools_called = [name for name, _, _ in hunter.tool_calls(run)]
    out.hunter_reply = str(getattr(run, "content", "") or "").strip()
    for line in _trace(out, live):
        say(f"   -> {line}")

    # 2. The gate: code checks what was saved. In cached mode save_job already ran these locks
    #    on every call; a live hunt can only be checked now, when the fetched pages are in hand.
    out.saved = jobs.saves_this_run()
    out.merged = out.saved - len(jobs.load())
    if live:
        never_read, _ = tools.lock_live_run(hunter.fetched_pages(run))
        out.unread = [job.url for job in never_read]
    saved = jobs.load()
    say(f"2. Gate: {out.saved} saved, {out.merged} duplicate merged, {len(saved)} to score")
    for url in out.unread:
        say(f"   dropped, never read: {url}")
    for job in saved:
        if job.downgraded:
            say(f"   marked Unclear, not backed by its quote on the page: {', '.join(job.downgraded)} of {job.title}, {job.company}")
    if not saved:
        return _nothing_saved(out)

    # 3. Score: plain code decides what you see. The model has no vote here.
    try:
        out.shortlist, out.dropped = rank(saved, resume, wants)
    except NotImplementedError as e:  # the template before TODOs 5 and 6
        out.status, out.reply = "todo", str(e)
        return out
    except jobs.RateError as e:
        out.status, out.reply = "error", str(e)
        return out
    say(f"3. Score (code): {len(out.shortlist)} kept, {len(out.dropped)} dropped")

    # 4. Proof: nothing is shown as proven unless its proof checks out.
    scored = list(out.shortlist)
    try:
        out.shortlist = prove(out.shortlist, resume, wants, say=say)
    except NotImplementedError as e:  # the template before TODOs 7 and 8: the shortlist stays, unproven
        say("4. Proof (code): not written yet, so every job is NO PROOF")
        out.status, out.reply = "todo", str(e)
        for m in scored:
            m.badge, m.reason, m.proven, m.unproven, m.notes, m.reposts = "NO PROOF", "", [], [], [], []
    out.rejected = [m for m in scored if m.badge == proof.REJECTED]
    save_shortlist(out.shortlist)
    return out


# --------------------------------------------------------------------------- printing the shortlist

LABELS = (("title", "title"), ("pay", "pay"), ("setup", "setup"), ("shift", "shift"), ("open_to_ph", "PH OK"))


def quoted_fields(job: Job) -> list[str]:
    """The fields whose quote was found on the page that was read."""
    backed = [name for name in jobs.GROUNDED_FIELDS if job.claims(name) and name not in job.downgraded]
    return [label for name, label in LABELS if name in backed]


def check_these(job: Job) -> list[str]:
    """What the page doesn't settle. Unclear never drops a job; it is shown as 'check this'."""
    return [label for name, label in (("open_to_ph", "open to PH"), ("setup", "setup"), ("shift", "shift"),
                                      ("title", "title")) if getattr(job, name) == "Unclear"]


def badge_line(m: Match) -> str:
    """The line under a job: its badge, who registered the posting and when, and which fields are proven."""
    job = m.job
    named = lambda names: ", ".join(label for name, label in LABELS if name in names)
    if m.badge in (proof.PROVEN, proof.PARTLY_PROVEN, proof.CURATED):
        confirmed = chain.when(datetime.fromisoformat(m.confirmed_at))
        line = f"{m.badge}  registered by {m.registrant}, confirmed {confirmed}" + (f": {named(m.proven)}" if m.proven else "")
        return line + (f" (not proven: {named(m.unproven)})" if m.unproven else "")
    if m.badge == proof.STALE:
        return f"{m.badge}  registered by {m.registrant}. {m.reason}"
    if m.badge != proof.NO_PROOF:  # REJECTED, UNVERIFIED ORIGIN, NOT CHECKED: the reason says it all
        return f"{m.badge}  {m.reason}"
    backed = ": quotes found on the page for " + ", ".join(quoted_fields(job)) if quoted_fields(job) else ""
    return f"{m.badge}  {jobs.host(job.url)}{backed}"


def chain_lines(registered_tx: str, confirmed_tx: str = "") -> list[str]:
    """The lines under a registrant: its transactions as links to the Prismo explorer.

        on chain   https://explorer.glassnet.prismo.network/tx/0x…     the registration
        confirmed  https://explorer.glassnet.prismo.network/tx/0x…     the latest confirmation, if any
    """
    return [f"{label}{chain.tx_link(tx)}" for label, tx in (("on chain   ", registered_tx), ("confirmed  ", confirmed_tx))
            if chain.tx_link(tx)]


def record_lines(m: Match) -> list[str]:
    """The explorer links that go with the badge line: only for a badge that names who registered the posting."""
    return chain_lines(m.registered_tx, m.confirmed_tx) if m.registrant else []


def repost_lines(m: Match, note: str) -> list[str]:
    """The explorer link that goes with a repost note: the transaction of whoever registered that copy."""
    for r in m.reposts:
        if note == f"the copy on {jobs.host(r['url'])} is {r['badge']}: {r['reason']}":
            return chain_lines(str(r.get("tx", "")))
    return []


def _match_lines(n: int, m: Match, width: int) -> list[str]:
    job, pad = m.job, " " * 8
    lines = [f"{n:>2}. {m.score:>2}  {f'{job.title}, {job.company}':<{width}}  {job.setup:<7} {jobs.pay_text(job)}"]
    lines.append(f"{pad}{badge_line(m)}")
    lines += [f"{pad}{line}" for line in record_lines(m)]
    for note in [*job.notes, *m.notes]:
        lines.append(f"{pad}! {note}")
        lines += [f"{pad}  {line}" for line in repost_lines(m, note)]
    if any(jobs.is_injection_flag(flag) for flag in job.red_flags):
        lines.append(f"{pad}! posting text tried to give the agent instructions (ignored)")
    if check_these(job):
        lines.append(f"{pad}? not stated on the page: {', '.join(check_these(job))} (check this)")
    if m.reasons:
        lines.append(pad + "   ".join(m.reasons))
    return lines


def shortlist_lines(out: Outcome) -> list[str]:
    """The ranked shortlist and the drop tally, as the lines the command line prints."""
    if out.wants is None or not (out.shortlist or out.dropped or out.rejected):
        return []
    lines = [f"Top matches for: {out.wants.headline()}"]
    width = max((len(f"{m.job.title}, {m.job.company}") for m in out.shortlist), default=0)
    for n, m in enumerate(out.shortlist, 1):
        lines += _match_lines(n, m, width)
    if not out.shortlist:
        lines.append("  No saved job passed your deal-breakers." if not out.rejected else
                     "  No job is left: every match's proof was rejected.")
    if out.rejected:
        lines += ["", *(f"Removed: {m.job.title}, {m.job.company}. REJECTED: {m.reason}" for m in out.rejected)]
    if out.dropped:
        tally: dict[str, int] = {}
        for d in out.dropped:
            tally[d.reasons[0]] = tally.get(d.reasons[0], 0) + 1
        parts = [f"{reason} ({count})" for reason, count in tally.items()]
        head = f"Dropped {len(out.dropped)}: "
        rows = [", ".join(parts[i:i + 3]) for i in range(0, len(parts), 3)]
        lines += ["", *((head if i == 0 else " " * len(head)) + row + ("," if i < len(rows) - 1 else "")
                        for i, row in enumerate(rows))]
    return lines


# --------------------------------------------------------------------------- tailoring

def tailor_job(number: int, note: str | None = None, say=print) -> TailorOutcome:
    """Tailor your resume bullets to one match. Nothing is saved until the honesty gate passes."""
    try:
        resume = profile.load_resume()
    except profile.ProfileError as e:
        return TailorOutcome("error", reply=str(e))
    shortlist = load_shortlist()
    if not shortlist:
        return TailorOutcome("error", reply="There is no shortlist yet. Run python hunt.py first.")
    if not 1 <= number <= len(shortlist):
        return TailorOutcome("error", reply=f"There is no match number {number}. Pick 1 to {len(shortlist)}.")
    match = shortlist[number - 1]
    job = match.job
    say(f"Tailor rewrites your bullets for: {job.title}, {job.company}")
    message = tailor_message(resume, job, jobs.page_read(job.url) or "", note)

    try:
        draft = tailor(message)
        result, tries = honesty.check(draft, resume), 1
        if not result.ok:
            # The feedback loop from Episode 1, run by code: the reason goes back once.
            say(f"Honesty gate: rule {result.rule} failed. {result.reason}")
            say("Sent the reason back to the Tailor once.")
            draft = tailor(retry_message(message, draft, result.rule, result.reason))
            result, tries = honesty.check(draft, resume), 2
    except TailorError as e:  # no key, or a wrong key
        return TailorOutcome("error", reply=friendly(str(e)), match=match)

    if not result.ok:
        say(f"Honesty gate: rule {result.rule} failed again. {result.reason}")
        return TailorOutcome("not_saved", "Nothing was saved. Rewrite that bullet yourself, or run it again.",
                             match, draft, result, None, tries)
    say(f"Honesty gate: {result.reason}")
    path = settings.OUT_DIR / f"{job.id}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(as_markdown(job, draft), encoding="utf-8")
    say(f"Saved: out/{path.name}")
    return TailorOutcome("saved", "", match, draft, result, path, tries)


# --------------------------------------------------------------------------- sharing and checking a proof

SHARE_FORMAT = "job-hunt-share/1"


def share(number: int, say=print) -> int:
    """python hunt.py --share N: put match N, its quotes and its proof in one file you can post in the group.

    Nobody has to trust the member who found the job. Whoever gets the file runs
    python hunt.py --verify on it, and their own agent does every check again.
    """
    shortlist = load_shortlist()
    if not shortlist:
        say("There is no shortlist yet. Run python hunt.py first.")
        return 1
    if not 1 <= number <= len(shortlist):
        say(f"There is no match number {number}. Pick 1 to {len(shortlist)}.")
        return 1
    match = shortlist[number - 1]
    job = match.job
    proof_file = settings.PROOFS_DIR / f"{job.id}.json"
    if not proof_file.exists():
        say(f"Match {number} ({job.title}, {job.company}) has no proof file, so there is nothing others could check.")
        return 1
    try:
        its_proof = json.loads(proof_file.read_text(encoding="utf-8"))
    except ValueError:
        say(f"proofs/{proof_file.name} is damaged, so it can't be shared. Get the repo's proofs/ folder back.")
        return 1
    bundle = {"format": SHARE_FORMAT, "shared_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "job": job.to_dict(), "proof": its_proof}
    link = chain.tx_link(match.registered_tx)
    if link:
        bundle["on_chain"] = {
            "note": "Where the record behind this proof was written, as the sharer's last hunt found it on the chain. "
                    "For people to click; python hunt.py --verify ignores it and asks the chain again.",
            "registrant": match.registrant, "registrant_address": match.registrant_address,
            "registered_tx": match.registered_tx, "registered_link": link,
            "confirmed_tx": match.confirmed_tx, "confirmed_link": chain.tx_link(match.confirmed_tx)}
    path = settings.OUT_DIR / f"share-{job.id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    say(f"Saved: out/{path.name}")
    say(f"It holds the job ({job.title}, {job.company}), the quotes behind each field, and its proof.")
    if link:
        say(f"And where its record was written on chain: {link}")
    say(f"Post that file in the group. Anyone can check it for themselves: python hunt.py --verify out/{path.name}")
    return 0


def _blank_job(company: str, title: str = "Unclear", url: str = "") -> Job:
    """A job that states nothing but its title and company, for a proof file that came without one."""
    return Job(url=url, title=title, company=company, setup="Unclear", open_to_ph="Unclear", shift="Unclear",
               pay_listed=False, pay_min=0, pay_max=0, pay_currency="None", pay_period="None", skills=[],
               years_required=0, still_open=True, red_flags=[], evidence={})


def _job_behind(job_id: str) -> tuple[Job | None, str]:
    """The job a bare proof file is about, and where it was found: your last hunt, else the sample posts."""
    for job in jobs.load():
        if job.id == job_id:
            return job, "from your last hunt"
    for post in cache.load_index():
        if jobs.slug(f"{post['company']} {post['title']}") == job_id:
            return _blank_job(post["company"], post["title"], post["url"]), "from the sample posts (title and link only)"
    return None, ""


def verify_file(path: str, say=print) -> int:
    """python hunt.py --verify FILE: run every check on a proof file or a shared file, and say what it proves."""
    file = Path(path)
    if not file.exists():
        say(f"There is no file at {path}.")
        return 1
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except ValueError:
        data = None
    if isinstance(data, dict) and isinstance(data.get("job"), dict) and isinstance(data.get("proof"), dict):
        job, where = Job.from_dict(data["job"]), "shared with its proof"     # a file made by --share
        found = proof.read(data["proof"], job.url, job.id)
    else:                                                                    # a proof file on its own
        named = data.get("job_id") if isinstance(data, dict) else None
        job, where = _job_behind(str(named or file.stem))
        found = proof.read_file(file, job.url if job else None)
    say(f"Checking {path} {chain.route()}")
    if job is None:
        # No job to tie it to: the company and the posting id are the file's own labels, which prove nothing.
        job = _blank_job(str(found.labels.get("company") or "an unnamed company"))
        say(f"   job     {job.company}, as the file itself claims. A label is not proof: check a file made by --share")
        say("           to tie the proof to a job's own link.")
    else:
        say(f"   job     {job.title}, {job.company}, {where}")
        say(f"   link    {job.url}")
    if not found.damaged:
        fits = "passes" if found.keep == 1 else "does NOT pass"
        say(f"   proves  {proof.facts_text(found.facts)}; {fits} the hidden profile's deal-breakers")
    m = Match(job, 0)
    try:
        check_match(m, found, chain.now())
    except NotImplementedError as e:  # the template before TODOs 7 and 8
        say(str(e))
        return 1
    except jobs.RateError as e:
        say(str(e))
        return 1
    say(badge_line(m))
    for line in record_lines(m):        # looked up on the chain just now: a link in the file is never used
        say(line)
    checks_out = (proof.PROVEN, proof.PARTLY_PROVEN, proof.CURATED)   # CURATED PROOF: checks out as the curator's word
    if m.badge in checks_out:
        say(m.reason)
    for note in m.notes:
        say(f"! {note}")
        for line in repost_lines(m, note):
            say(f"  {line}")
    if chain.route_note():
        say(f"({chain.route_note()})")
    return 0 if m.badge in checks_out else 1


# --------------------------------------------------------------------------- real jobs for the curator (host only)

CURATE_NOTE = ("Written by python hunt.py --curate from the last hunt's shortlist; do not edit by hand. "
               "prover/curate.py proves exactly these and registers them as the Agent Builders PH curator.")


def _where(path: Path) -> str:
    """'prover/curated_postings.json': a path as the host types it, never the folder the repo is in."""
    try:
        return path.resolve().relative_to(settings.ROOT).as_posix()
    except ValueError:
        return path.name


def curate(say=print) -> int:
    """python hunt.py --curate (host only): hand the last hunt's real jobs to the curator's prover.

    A live hunt finds real jobs, and no real employer registers its posting for this workshop, so
    every one of them is NO PROOF. The host can read a posting and vouch for it as the Agent
    Builders PH curator: prover/curate.py proves the job's facts and registers them from the
    curator's own address, and members see CURATED PROOF. The prover has its own environment and
    never imports this app (that would load .env), so this writes down what it needs, in the shape
    of prover/sample_postings.json: per job its id, company, title, link, posting id, title hash,
    the six facts (jobs.facts) and the keep bit.

    It reads data/shortlist.json for which jobs, and data/jobs.json for each job as the Hunter
    saved it, before any proof check could mark a field Unclear.

    Only a job whose keep bit is 1 for the sample profile is written: a Proof of Fit means
    something only when it says "these facts pass the deal-breakers", and the proof is made
    against the one profile pinned in chain.json, the sample person's. So it refuses outright when
    me/wants.json is not that profile, and lists every job it leaves out, with the reason.

    Pay in US dollars becomes pesos with today's USD_TO_PHP (and HOURS_PER_MONTH for hourly pay).
    The facts are proven with the rate written in the file; a member whose .env holds another rate
    works out another peso figure, and grounding shows that pay as not proven.
    """
    target = settings.CURATED_JSON
    if not target.parent.is_dir():
        say(f"--curate is for the session host: there is no {_where(target.parent)}/ folder here, "
            "so there is no prover to hand the jobs to.")
        return 1
    try:
        wants, sample = profile.load_wants(), profile.load_wants(settings.SAMPLE_WANTS_JSON)
    except profile.ProfileError as e:
        say(str(e))
        return 1
    vector = score.profile_vector(sample)
    if score.profile_vector(wants) != vector:
        say(f"Nothing was written: {_where(settings.WANTS_JSON)} is not the sample profile "
            f"({_where(settings.SAMPLE_WANTS_JSON)}). Every Proof of Fit is made against the one profile pinned in "
            "chain.json, the sample person's, and a shortlist made with other wants is not that profile's. "
            "Hunt with the sample wants (copy me/sample/wants.json to me/wants.json), then run --curate again.")
        return 1
    if not settings.USD_TO_PHP:
        say(jobs.RATE_HELP)
        return 1
    shortlist = load_shortlist()
    if not shortlist:
        say("There is no shortlist yet. Run a live hunt first (SEARCH_MODE=live), then python hunt.py --curate.")
        return 1

    saved = {job.id: job for job in jobs.load()}
    vouching = {a.lower() for a in proof.curator_addresses()}
    rows, left_out = [], []
    for m in shortlist:
        job = saved.get(m.job.id, m.job)       # as the Hunter saved it
        leave = lambda why: left_out.append({"job_id": job.id, "company": job.company, "title": job.title,
                                             "url": job.url, "why": why})
        existing = settings.PROOFS_DIR / f"{job.id}.json"
        if existing.exists():
            try:
                label = str(json.loads(existing.read_text(encoding="utf-8")).get("employer") or "")
            except (OSError, ValueError, AttributeError):
                label = ""
            if label.lower() not in vouching:  # an employer's proof (the samples): the curator never replaces it
                leave(f"it already has a proof file, proofs/{existing.name}, that is not the curator's")
                continue
        try:
            facts = jobs.facts(job)
        except jobs.RateError as e:
            say(str(e))
            return 1
        if not score.keep_bit(facts, vector):
            try:
                why = [r for r in score.deal_breakers(job, sample) if not r.startswith("red flag")]
            except NotImplementedError:
                why = []
            leave("its facts fail the sample profile's deal-breakers (keep = 0)" + (f": {', '.join(why)}" if why else "")
                  + ". A proof of that would say 'does not fit'.")
            continue
        rows.append({"status": "curated", "job_id": job.id, "company": job.company, "title": job.title,
                     "url": job.url, "posting_id": job.posting_id, "title_hash": job.title_hash,
                     "facts": dict(zip(jobs.FACT_FIELDS, facts)), "keep": 1})

    for row in left_out:
        say(f"left out: {row['title']}, {row['company']}: {row['why']}")
    if not rows:
        say(f"Nothing on this shortlist can get a curated proof, so {_where(target)} was not changed.")
        return 1

    # The curated set grows hunt by hunt: a job curated earlier stays while its proof file is there.
    # (To retire one, delete its row here and its proof file; prover/curate.py prove then forgets it.)
    earlier, before, held = [], [], []
    if target.exists():
        try:
            old = json.loads(target.read_text(encoding="utf-8"))
            before, held = old.get("postings", []), old.get("left_out", [])
        except (OSError, ValueError, AttributeError):
            before, held = [], []
    # A listing the host held back by hand stays held back: a later hunt that finds it again never re-offers it.
    held = [h for h in held if isinstance(h, dict) and str(h.get("why", "")).startswith("held back by the curator")]
    held_ids = {h.get("job_id") for h in held} | {h.get("url") for h in held}
    for row in [r for r in rows if r["job_id"] in held_ids or r["url"] in held_ids]:
        rows.remove(row)
        say(f"left out: {row['title']}, {row['company']}: held back by the curator earlier (see {_where(target)})")
    left_out = [r for r in left_out if r["job_id"] not in held_ids] + held
    if not rows and not before:
        say(f"Nothing on this shortlist can get a curated proof, so {_where(target)} was not changed.")
        return 1
    if target.exists():
        # A job curated earlier keeps the row its proof and its record on chain were made from. Claude may
        # read the page a little differently today; the curator vouched for what was registered then.
        curated = {r.get("job_id"): r for r in before if isinstance(r, dict)
                   and (settings.PROOFS_DIR / f"{r.get('job_id')}.json").exists()}
        found_again = [curated[r["job_id"]] for r in rows if r["job_id"] in curated]
        rows = [r for r in rows if r["job_id"] not in curated]
        new_ids = {r["job_id"] for r in rows} | {r["posting_id"] for r in rows}
        earlier = [r for r in curated.values() if r not in found_again
                   and r.get("job_id") not in new_ids and r.get("posting_id") not in new_ids] + found_again
    rows = earlier + rows
    text = json.dumps({
        "note": CURATE_NOTE,
        "made_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "usd_to_php": settings.USD_TO_PHP,
        "hours_per_month": settings.HOURS_PER_MONTH,
        "profile": dict(zip(score.PROFILE_FIELDS, vector)),
        "postings": rows,
        "left_out": left_out,
    }, indent=2, ensure_ascii=False)
    target.write_text(text + "\n", encoding="utf-8", newline="\n")
    say(f"Saved: {_where(target)}: {len(rows)} job{'s' if len(rows) != 1 else ''} for the curator to prove "
        f"(USD_TO_PHP {settings.USD_TO_PHP:g}):")
    for row in rows:
        kept = " (curated earlier)" if row in earlier else ""
        say(f"   {row['title']}, {row['company']}  {jobs.host(row['url'])}  facts {list(row['facts'].values())}{kept}")
    say("Read each posting yourself before you vouch for it. Then, in the prover's environment: "
        "python prover/curate.py prove --add --dry-run, then python prover/curate.py prove --add "
        "(--add proves and registers only the jobs not curated yet)")
    return 0


# --------------------------------------------------------------------------- the command line

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Find roles that fit you, see why, and tailor your resume to the best one.")
    p.add_argument("--tailor", metavar="N", type=int, help="tailor your resume bullets to match number N of the last hunt")
    p.add_argument("--note", metavar="TEXT", help="with --tailor: a note for the Tailor, e.g. 'lead with the chatbot'")
    p.add_argument("--share", metavar="N", type=int, help="write match number N, its quotes and its proof to out/")
    p.add_argument("--verify", metavar="FILE", help="check a proof file, or a file made by --share")
    p.add_argument("--curate", action="store_true",
                   help="host only: write the last hunt's real jobs to prover/curated_postings.json for the curator")
    args = p.parse_args(argv)
    if args.note and args.tailor is None:
        p.error("--note goes with --tailor N")

    if args.curate:
        return curate()
    if args.share is not None:
        return share(args.share)
    if args.verify:
        return verify_file(args.verify)
    if args.tailor is not None:
        done = tailor_job(args.tailor, args.note)
        if done.reply:
            print(done.reply)
        return 0 if done.status == "saved" else 1

    out = hunt_jobs()
    print()
    for line in shortlist_lines(out):
        print(line)
    if out.reply:
        print(out.reply)
    return 0 if out.status == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
