"""Grounding: every field Claude saved must equal what the proof makes public (Phase 3, TODO 8).

    grounded = ground(job, proof)        # Grounded(proven=[...], unproven=[...])

The idea in plain words. This is where the AI and the cryptography meet. Claude read a page and
saved a job: a title, a setup, a shift, a pay figure. The proof makes six facts public, and the
employer's own address registered those same facts on chain, with a hash of the title. So for
each field Claude stated, code asks one question: is that what the employer registered?

    title         sha256 of the saved title equals the registered title hash
    setup         Remote / Hybrid / Onsite equals the proven setup fact
    open_to_ph    Yes / No equals the proven fact
    shift         Day / Night / Flexible equals the proven fact
    pay           the top of the saved range, in pesos a month, equals the proven amount
    status        a job saved as closed is proven closed

A field that does not match is downgraded: it becomes Unclear (pay: not listed), never a guess, and
the job is scored again. So a misread "PHP 165,000" can never push a job up your list.

A field Claude did not state (Unclear, pay not listed) is skipped: there is nothing to prove.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import jobs
from .jobs import GROUNDED_FIELDS, Job
from .proof import Proof


@dataclass
class Grounded:
    proven: list[str] = field(default_factory=list)      # the fields the proof backs up
    unproven: list[str] = field(default_factory=list)    # the fields it contradicts; each was downgraded


# --------------------------------------------------------------------------- one field against the proof
# Written for members.

def matches(job: Job, name: str, proof: Proof) -> bool:
    """Is what Claude saved for this field the same as what the proof makes public?"""
    still_open, open_to_ph, setup, shift, pay_listed, pay_top = proof.facts
    if name == "title":      # the title is not one of the six facts: the registry holds its hash
        return proof.record is not None and job.title_hash == proof.record.title_hash
    if name == "setup":
        return jobs.SETUP_CODE[job.setup] == setup
    if name == "open_to_ph":
        return jobs.OPEN_TO_PH_CODE[job.open_to_ph] == open_to_ph
    if name == "shift":
        return jobs.SHIFT_CODE[job.shift] == shift
    if name == "pay":        # the money math is code: jobs.monthly_php, the same one the facts were made with
        return pay_listed == 1 and jobs.monthly_php(job) == pay_top
    if name == "status":
        return (1 if job.still_open else 0) == still_open
    raise ValueError(f"{name} is not one of {', '.join(GROUNDED_FIELDS)}")


# --------------------------------------------------------------------------- every field of one job

def ground(job: Job, proof: Proof) -> Grounded:
    """Sort the fields Claude stated into proven and unproven, and downgrade the unproven ones."""
    proven, unproven = [], []
    # TODO 8: check each field Claude stated against the proof.
    #
    # What to do: delete the raise line at the bottom of this function, and put the loop in its
    # place. The for line starts with 4 spaces, like this comment; each line inside it 4 more.
    # MODULE.md section 7 shows the whole function: everything down to proven, unproven = [], []
    # is already here, so paste from the for line down.
    #
    # for name in GROUNDED_FIELDS:            # title, setup, open_to_ph, shift, pay, status
    #     if not job.claims(name):
    #         continue                        # the page didn't say, so there is nothing to prove
    #     if matches(job, name, proof):
    #         proven.append(name)
    #     else:
    #         unproven.append(name)
    #         job.downgrade(name)             # becomes Unclear (pay: not listed), then the job is scored again
    # return Grounded(proven, unproven)
    raise NotImplementedError("TODO 8: write the loop in ground() in job_hunt/ground.py")
