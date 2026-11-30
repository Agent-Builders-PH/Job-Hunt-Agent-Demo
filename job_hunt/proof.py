"""Proof of Fit: load a job's proof and check it (Phase 3, TODO 7).

    found = proof.load(job)                              # proofs/<job id>.json, or None
    result = proof.check(found, job.company, chain.now())
    proof.badge(result)                                  # PROVEN, REJECTED, UNVERIFIED ORIGIN, STALE, NOT CHECKED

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

Only the bytes in "calldata" are proven. Everything else in a proof file (company, employer,
posting_id, made_at, readable) is a label for human eyes. This file never believes a label: the
facts come from decoding the bytes, the posting id from the job's own link, and the employer's
addresses from employers.json.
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

PROVEN, PARTLY_PROVEN = "PROVEN", "PARTLY PROVEN"
UNVERIFIED_ORIGIN, STALE, REJECTED = "UNVERIFIED ORIGIN", "STALE", "REJECTED"
NO_PROOF, NOT_CHECKED = "NO PROOF", "NOT CHECKED"
BADGE_WHEN_CHECK_FAILS = {1: REJECTED, 2: UNVERIFIED_ORIGIN, 3: STALE}


@dataclass
class ProofResult:
    ok: bool
    check: int         # the check that failed; 0 when every check passed, or when none could be run
    reason: str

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

def employers() -> dict[str, list[str]]:
    """employers.json: company name -> the chain addresses it registers its postings from."""
    if not settings.EMPLOYERS_JSON.exists():
        return {}
    listed = json.loads(settings.EMPLOYERS_JSON.read_text(encoding="utf-8")).get("employers", {})
    return {name: [str(a) for a in entry.get("addresses", [])] for name, entry in listed.items()}


def addresses_for(company: str) -> list[str]:
    """The company's own addresses. Empty when employers.json does not list the company."""
    wanted = norm(company)
    return [address for name, addresses in employers().items() if norm(name) == wanted for address in addresses]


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
    #   Check 1: is the proof real?
    #       if not accepted(proof):
    #           return ProofResult(False, 1, "The verifier contract on Prismo rejects this proof: edited or forged.")
    #   Check 2: whose facts are they?
    #       record = registered(proof, addresses_for(company))
    #       if record is None:
    #           return ProofResult(False, 2, f"No address of {company} registered these facts for this posting.")
    #   Check 3: still true?    (MAX_PROOF_AGE is 72 hours)
    #       if now - record.confirmed_at > MAX_PROOF_AGE:
    #           return ProofResult(False, 3, f"Last confirmed {(now - record.confirmed_at).days} days ago. "
    #                                        "Ask the employer to confirm it again.")
    #   All three passed:
    #       return ProofResult(True, 0, "Accepted on Prismo, registered by the employer, and fresh.")
    raise NotImplementedError("TODO 7: write the three checks in verify() in job_hunt/proof.py")


# --------------------------------------------------------------------------- what hunt.py calls
# Written for members.

def check(proof: Proof, company: str, now: datetime) -> ProofResult:
    """Every check on one proof. First what the file itself shows, with no chain call; then verify()."""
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
        return verify(proof, company, now)
    except NotChecked as e:
        return ProofResult(False, 0, str(e))


def badge(result: ProofResult, unproven: list[str] | None = None) -> str:
    """The badge a checked proof earns. `unproven` is what grounding had to downgrade (ground.py)."""
    if result.ok:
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
    """'Bituin Labs (0x7b6a…5491)': who registered a record, by the name employers.json gives the address."""
    name = name_of(record.employer)
    return f"{name} ({short(record.employer)})" if name else short(record.employer)
