"""Proof of Fit: load a job's proof and check it (Phase 3, TODO 7).

    found = proof.load(job)                              # proofs/<job id>.json, or None
    result = proof.check(found, job.company, chain.now())
    proof.badge(result)        # PROVEN, CURATED PROOF, REJECTED, UNVERIFIED ORIGIN, STALE, NOT CHECKED

The idea in plain words. The host made a zero-knowledge proof for each sample job: "these six
posting facts pass every deal-breaker of a profile I am keeping hidden". Anyone can check that
statement without seeing the profile. A proof alone is not enough, though. It does not say whose
facts they are, or whether they are still true. So three checks run, in order:

    1  is the proof real?      the verifier contract on Prismo accepts exactly these bytes
    2  whose facts are they?   one of the company's own addresses registered the same facts
    3  still true?             the employer confirmed that record within the last 72 hours

    check 1 fails   REJECTED            edited or forged: the job leaves the shortlist
    check 2 fails   UNVERIFIED ORIGIN   a repost, or somebody else claiming the company
    check 3 fails   STALE               ask the employer to confirm it again
    no answer       NOT CHECKED         the chain was not reached: never proven, never rejected

Real jobs from the live web have no employer on chain: Bituin Labs is made up, a real company is
not going to register its posting for this workshop. So the host plays a second role, the
Agent Builders PH curator, with its own address in the "curators" part of employers.json. When
check 2 fails, and only then, check() asks one more question: did the curator register exactly
these facts for this posting (the job's own link)?

    CURATED PROOF   the proof is accepted on Prismo, and the curator registered the same facts
                    for this posting within 72 hours. It says "the curator read this posting, and
                    these facts pass the hidden deal-breakers". It does NOT say the employer
                    published the posting, or that the employer stands behind the facts.

    the employer registered it too        PROVEN: an employer's own registration always wins
    the employer registered OTHER facts   UNVERIFIED ORIGIN: the curator never overrules the employer
    the curator's record is old           STALE, the same 72-hour rule
    the curator registered other facts    it does not count: UNVERIFIED ORIGIN
    a curator's address under a company   still not that company's: a curator never passes check 2

Grounding (ground.py) runs for a curated job as for a proven one. A field it downgrades is shown
as "not proven" beside the badge, which stays CURATED PROOF: there is no PARTLY CURATED. The
badge already says "weaker than the employer's word", and the downgraded fields are listed on it,
so one more badge would add a word to learn and no information.

One honest limit. The registry has no company field: a record binds the link (posting id), the
title hash and the six facts. So a curated record says which link and which facts, not which
company; the company name beside it is what the Hunter saved from that page.

Only the bytes in "calldata" are proven. Everything else in a proof file (company, employer,
posting_id, made_at, readable) is a label for human eyes. This file never believes a label: the
facts come from decoding the bytes, the posting id from the job's own link, and the employer's
and curator's addresses from employers.json.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import chain, jobs, settings
from .jobs import Job, norm

MAX_PROOF_AGE = timedelta(hours=72)
FORMAT = "job-hunt-proof-of-fit/1"

PROVEN, PARTLY_PROVEN, CURATED = "PROVEN", "PARTLY PROVEN", "CURATED PROOF"
UNVERIFIED_ORIGIN, STALE, REJECTED = "UNVERIFIED ORIGIN", "STALE", "REJECTED"
NO_PROOF, NOT_CHECKED = "NO PROOF", "NOT CHECKED"
BADGE_WHEN_CHECK_FAILS = {1: REJECTED, 2: UNVERIFIED_ORIGIN, 3: STALE}


@dataclass
class ProofResult:
    ok: bool
    check: int         # the check that failed; 0 when every check passed, or when none could be run
    reason: str
    curated: bool = False   # the facts rest on the community curator's record, not the employer's

    @property
    def not_checked(self) -> bool:
        """No check failed, yet the proof did not pass: the chain gave no answer."""
        return not self.ok and self.check == 0


@dataclass
class Proof:
    """One proof file, as far as it can be trusted."""
    job_id: str
    calldata: str                    # THE PROOF: the exact bytes the verifier contract checks
    posting_id: str                  # sha256 of the job's own link, worked out here (never the file's label)
    facts: list[int] = field(default_factory=list)    # decoded from the calldata: jobs.FACT_FIELDS order
    keep: int = 0                    # decoded: 1 means the facts pass the hidden profile's deal-breakers
    profile_commitment: str = ""     # decoded: which profile the proof is about
    labels: dict = field(default_factory=dict)        # what the file says about itself. Not proven.
    damaged: str = ""                # why the file can't be read as a proof, when it can't
    record: chain.Record | None = None                # filled by check 2: the registry record that matches


class NotChecked(Exception):
    """The chain gave no answer, so the check could be neither passed nor failed. Carries the reason."""


# --------------------------------------------------------------------------- loading a proof file
# Written for members.

def read(data: dict, url: str | None, job_id: str = "") -> Proof:
    """A proof file's contents -> a Proof. `url` is the job's own link; its sha256 is the posting id.

    With no link at hand (python hunt.py --verify on a bare proof file) the file's own posting_id
    label is used, and the caller says so: a label is a claim, not proof.
    """
    labels = {name: data.get(name) for name in ("company", "employer", "posting_id", "made_at")}
    posting = jobs.posting_id(url) if url else str(labels.get("posting_id") or "")
    found = Proof(job_id or str(data.get("job_id", "")), str(data.get("calldata", "")), posting, labels=labels)
    try:
        public = chain.decode(found.calldata)
    except chain.CalldataError as e:
        found.damaged = (f"The proof file is damaged or was edited: {e} "
                         "Get the repo's proofs/ folder back.")
        return found
    found.facts, found.keep, found.profile_commitment = public.facts, public.keep, public.profile_commitment
    return found


def read_file(path: str | Path, url: str | None, job_id: str = "") -> Proof:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as e:
        return Proof(job_id or path.stem, "", jobs.posting_id(url) if url else "",
                     damaged=f"The proof file can't be read ({type(e).__name__}): it is damaged or was edited. "
                             "Get the repo's proofs/ folder back.")
    return read(data, url, job_id or path.stem)


def load(job: Job) -> Proof | None:
    """The proof for one job: proofs/<job id>.json. None when nobody proved this job."""
    path = settings.PROOFS_DIR / f"{job.id}.json"
    return read_file(path, job.url, job.id) if path.exists() else None


# --------------------------------------------------------------------------- employers.json
# Written for members.

def _listed(part: str) -> dict[str, list[str]]:
    """One part of employers.json ("employers" or "curators"): name -> its chain addresses."""
    if not settings.EMPLOYERS_JSON.exists():
        return {}
    listed = json.loads(settings.EMPLOYERS_JSON.read_text(encoding="utf-8")).get(part, {})
    return {name: [str(a) for a in entry.get("addresses", [])] for name, entry in listed.items()}


def employers() -> dict[str, list[str]]:
    """employers.json: company name -> the chain addresses it registers its postings from."""
    return _listed("employers")


def curators() -> dict[str, list[str]]:
    """employers.json, its "curators" part: curator name -> the addresses it registers postings from.

    Kept apart from the employers on purpose. A curator vouches that it read a posting; it is
    nobody's employer, so its addresses are never handed to check 2.
    """
    return _listed("curators")


def curator_addresses() -> list[str]:
    return [address for addresses in curators().values() for address in addresses]


def curator_name(address: str) -> str:
    """Which curator holds this address? '' when none."""
    for name, addresses in curators().items():
        if address.lower() in (a.lower() for a in addresses):
            return name
    return ""


def addresses_for(company: str) -> list[str]:
    """The company's own addresses. Empty when employers.json does not list the company.

    A curator's address is left out even when somebody lists it under a company too: a curator
    can vouch for a posting, never stand in for its employer.
    """
    wanted, vouching = norm(company), {a.lower() for a in curator_addresses()}
    return [address for name, addresses in employers().items() if norm(name) == wanted
            for address in addresses if address.lower() not in vouching]


def name_of(address: str) -> str:
    """Whose address is this, according to employers.json? '' when nobody's."""
    for name, addresses in employers().items():
        if address.lower() in (a.lower() for a in addresses):       # addresses compare without their capitals
            return name
    return ""


# --------------------------------------------------------------------------- the two questions, asked for one proof
# Written for members. Each helper answers one check's question, and raises
# NotChecked when the chain gave no answer, so "no answer" can never be
# mistaken for a yes or a no.

def accepted(proof: Proof) -> bool:
    """Check 1's question: does the verifier contract on Prismo accept exactly these bytes?"""
    verdict = chain.accepts(proof.calldata)
    if not verdict.checked:
        raise NotChecked(verdict.detail)
    return verdict.accepted


def registered(proof: Proof, addresses: list[str]) -> chain.Record | None:
    """Check 2's question: the record one of these addresses holds for this posting, with the same facts.

    None when no address registered the posting, or when what it registered is not what the proof
    proves. The record found is also kept on the proof (proof.record), for the badge line and for
    grounding the title.
    """
    unanswered = ""
    for address in addresses:
        lookup = chain.registered(address, proof.posting_id)
        if not lookup.checked:
            unanswered = lookup.detail
        elif lookup.record is not None and lookup.record.facts == proof.facts:
            proof.record = lookup.record
            return lookup.record
    if unanswered:
        raise NotChecked(unanswered)
    return None


def who_registered(posting_id: str, not_these: list[str]) -> str:
    """Which other listed employer registered this posting? Its name, or ''. Used for the repost line."""
    skip = {a.lower() for a in not_these}
    for name, addresses in employers().items():
        for address in addresses:
            if address.lower() not in skip and chain.registered(address, posting_id).record is not None:
                return name
    return ""


# --------------------------------------------------------------------------- the three checks

def verify(proof: Proof, company: str, now: datetime) -> ProofResult:
    """The three checks, in order. The first one that fails stops here and names itself."""
    # TODO 7: the three checks, in order. The first one that fails returns ProofResult(False, <check>, "<why>").
    # Check 1: is the proof real? Check 2: whose facts are they? Check 3: still true? (MAX_PROOF_AGE is 72 hours)
    #
    # What to do: delete the raise line at the bottom of this function, and put these lines in its
    # place. Each line starts with 4 spaces, like this comment (8 under an if). MODULE.md section 7
    # shows the whole function: the def line and the docstring are already here, so paste only the
    # lines under the docstring.
    #
    # if not accepted(proof):                                         # check 1
    #     return ProofResult(False, 1, "The verifier contract on Prismo rejects this proof: edited or forged.")
    # record = registered(proof, addresses_for(company))              # check 2
    # if record is None:
    #     return ProofResult(False, 2, f"No address of {company} registered these facts for this posting.")
    # if now - record.confirmed_at > MAX_PROOF_AGE:                   # check 3
    #     return ProofResult(False, 3, f"Last confirmed {(now - record.confirmed_at).days} days ago. "
    #                                  "Ask the employer to confirm it again.")
    # return ProofResult(True, 0, "Accepted on Prismo, registered by the employer, and fresh.")
    raise NotImplementedError("TODO 7: write the three checks in verify() in job_hunt/proof.py")


# --------------------------------------------------------------------------- what hunt.py calls
# Written for members.

def employer_record(proof: Proof, company: str) -> chain.Record | None:
    """Any record one of the company's own addresses holds for this posting, whatever its facts."""
    for address in addresses_for(company):
        lookup = chain.registered(address, proof.posting_id)
        if not lookup.checked:
            raise NotChecked(lookup.detail)
        if lookup.record is not None:
            return lookup.record
    return None


def curated(proof: Proof, company: str, now: datetime, failed: ProofResult) -> ProofResult:
    """Check 2 failed. Did the community curator register exactly these facts for this posting?

    The curator is asked through registered(), the same question check 2 asks the company's
    addresses, so its record must hold the very facts the proof proves. Then the same 72-hour
    rule as check 3. `failed` is check 2's own result, given back when the curator has no record.
    """
    if not curator_addresses():
        return failed                  # no curator listed: check 2's answer stands, word for word
    if employer_record(proof, company) is not None:
        # The employer registered this posting with other facts. Its word wins, and it disagrees.
        return ProofResult(False, 2, f"{company} registered other facts for this posting than the proof proves. "
                                     "The employer's own record wins over a curator's.")
    record = registered(proof, curator_addresses())
    if record is None:
        return failed
    name, age = curator_name(record.employer), now - record.confirmed_at
    if age > MAX_PROOF_AGE:
        return ProofResult(False, 3, f"The {name}, not {company}, registered these facts. Last confirmed "
                                     f"{age.days} days ago. Ask the curator to confirm it again.", curated=True)
    return ProofResult(True, 0, f"Accepted on Prismo, and registered by the {name}, not by {company}: the curator "
                                "read this posting, and these facts pass the hidden deal-breakers. It does not say "
                                f"{company} published it.", curated=True)


def check(proof: Proof, company: str, now: datetime) -> ProofResult:
    """Every check on one proof. First what the file itself shows, with no chain call; then verify().

    When verify() fails check 2, and only then, the curator's record is tried (curated() above).
    """
    # A file that is not laid out as a proof proves nothing.
    if proof.damaged:
        return ProofResult(False, 1, proof.damaged)
    # "Accepted" is not "fit": the verifier also accepts an honest proof that says the posting FAILS.
    if proof.keep != 1:
        return ProofResult(False, 1, "This proof says the posting does NOT pass the profile's deal-breakers "
                                     "(keep = 0). It is not a Proof of Fit.")
    # Anyone can prove that a job fits a profile they made up. Only the pinned profile counts.
    if proof.profile_commitment.lower() != chain.pinned_commitment():
        return ProofResult(False, 1, "This proof is about another profile than the one pinned in chain.json, "
                                     "so it says nothing about this community's deal-breakers.")
    try:
        result = verify(proof, company, now)
        if result.check == 2:          # a real proof, but none of the company's addresses registered these facts
            result = curated(proof, company, now, result)
        return result
    except NotChecked as e:
        return ProofResult(False, 0, str(e))


def badge(result: ProofResult, unproven: list[str] | None = None) -> str:
    """The badge a checked proof earns. `unproven` is what grounding had to downgrade (ground.py).

    A curated proof stays CURATED PROOF with fields downgraded; the badge line lists them.
    """
    if result.ok:
        if result.curated:
            return CURATED
        return PARTLY_PROVEN if unproven else PROVEN
    return BADGE_WHEN_CHECK_FAILS.get(result.check, NOT_CHECKED)


def check_link(company: str, url: str) -> ProofResult:
    """Check 2 alone, for one more link of a job (a repost): did the company itself register this link?"""
    posting, own = jobs.posting_id(url), addresses_for(company)
    answers = [chain.registered(address, posting) for address in own]
    if any(a.record is not None for a in answers):
        return ProofResult(True, 0, f"{company} registered this link too.")
    unanswered = next((a.detail for a in answers if not a.checked), "")
    if unanswered:
        return ProofResult(False, 0, unanswered)
    other = who_registered(posting, own)
    if other:
        return ProofResult(False, 2, f"it was registered by {other}, not by {company}")
    return ProofResult(False, 2, f"no address of {company} registered it")


# --------------------------------------------------------------------------- saying it in words

def facts_text(facts: list[int]) -> str:
    """The six public facts as a person would say them."""
    back = lambda codes, value: next((name for name, code in codes.items() if code == value), "?")
    still_open, open_to_ph, setup, shift, pay_listed, pay_top = facts
    return "; ".join([
        "open" if still_open else "closed",
        f"open to PH: {back(jobs.OPEN_TO_PH_CODE, open_to_ph)}",
        f"setup: {back(jobs.SETUP_CODE, setup)}",
        f"shift: {back(jobs.SHIFT_CODE, shift)}",
        f"pay up to {jobs.peso(pay_top)} a month" if pay_listed else "pay not listed",
    ])


def short(address: str) -> str:
    """'0x7b6a…5491': enough of an address to recognise it."""
    return f"{address[:6]}…{address[-4:]}"


def registrant(record: chain.Record) -> str:
    """'Bituin Labs (0x7b6a…5491)': who registered a record, by the name employers.json gives the address.

    A curator's address is named as the curator ('Agent Builders PH curator (0x…)'), never as a company.
    """
    name = curator_name(record.employer) or name_of(record.employer)
    return f"{name} ({short(record.employer)})" if name else short(record.employer)
