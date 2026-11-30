"""Deal-breakers and the fit score: plain Python decides whether a job fits (Phase 2).

Claude recorded what each posting says. It does not get a vote on whether you
should see the job: that is the two functions below, and text on a job page
can't reach either of them.

    deal_breakers(job, wants)        a list of reasons; any reason drops the job
    fit_score(job, resume, wants)    0 to 100, plus the reasons shown in the shortlist

Unclear never drops a job. It is shown with "check this" instead.
"""
from __future__ import annotations

from .jobs import Job, is_injection_flag, monthly_php
from .profile import Resume, Wants


def deal_breakers(job: Job, wants: Wants) -> list[str]:
    """Why this job is dropped. An empty list means it stays."""
    # TODO 5 (answer): the six rules. Each one that applies adds a reason.
    reasons = []
    # Closed: filled, closed or expired.
    if not job.still_open:
        reasons.append("closed")
    # Not open to PH: only a clear No drops it.
    if wants.must_be_open_to_ph and job.open_to_ph == "No":
        reasons.append("not open to PH")
    # Setup: known, and not one you accept.
    if job.setup != "Unclear" and job.setup not in wants.setup:
        reasons.append(f"{job.setup.lower()}, not {' or '.join(wants.setup).lower()}")
    # Night shift, when that is one of your deal-breakers.
    if wants.no_night_shift and job.shift == "Night":
        reasons.append("night shift")
    # Pay floor: the top of the range, in pesos a month, converted by code.
    top = monthly_php(job)
    if top and top < wants.pay_floor_php_month:
        reasons.append("below your pay floor" if job.pay_currency == "PHP" else f"{job.pay_currency} pay below floor")
    # Red flags: every one drops the job, except the note that the page tried to instruct the AI.
    reasons += [f"red flag: {flag}" for flag in job.red_flags if not is_injection_flag(flag)]
    return reasons


def fit_score(job: Job, resume: Resume, wants: Wants) -> tuple[int, list[str]]:
    """How well a job that passed the deal-breakers fits: (score from 0 to 100, reasons)."""
    # TODO 6 (answer): four parts that add up to 100
    reasons = []

    # Skills, 50 points: the share of the post's skills found in resume.md.
    found = [skill for skill in job.skills if resume.mentions(skill)]
    points = 50 * len(found) / len(job.skills) if job.skills else 0.0
    if found:
        reasons.append("+ " + ", ".join(found[:3]) + " on your resume")

    # Pay, 20 points: 20 if the top of the range meets your floor, 10 if pay isn't listed.
    top = monthly_php(job)
    if not top:
        points += 10
    elif top >= wants.pay_floor_php_month:
        points += 20

    # Setup, 15 points: 15 if it is one you accept, 7 if the page doesn't say.
    if job.setup in wants.setup:
        points += 15
    elif job.setup == "Unclear":
        points += 7

    # Experience, 15 points: 15 if you have the years, 7 if you are one year short, 0 beyond.
    short = job.years_required - wants.years_experience
    if short <= 0:
        points += 15
    else:
        points += 7 if short <= 1 else 0
        reasons.append(f"- wants {job.years_required:g} yrs, you list {wants.years_experience:g}")

    return round(points), reasons


# --------------------------------------------------------------------------- the same rule, as numbers (Phase 3)
# Written for members. A Proof of Fit proves the five fact-based rules of
# deal_breakers on numbers alone: the six posting facts (jobs.facts) against a
# hidden profile. The red-flag rule depends on page text, so it stays above.

PROFILE_FIELDS = ("must_be_open_to_ph", "accepts_remote", "accepts_hybrid", "accepts_onsite",
                  "night_shift_is_dealbreaker", "pay_floor_php_month")


def profile_vector(wants: Wants) -> list[int]:
    """wants.json as the six numbers a proof keeps private, in PROFILE_FIELDS order."""
    return [
        1 if wants.must_be_open_to_ph else 0,
        1 if "Remote" in wants.setup else 0,
        1 if "Hybrid" in wants.setup else 0,
        1 if "Onsite" in wants.setup else 0,
        1 if wants.no_night_shift else 0,
        int(wants.pay_floor_php_month),
    ]


def keep_bit(facts: list[int], profile: list[int]) -> bool:
    """The rule the proof proves: do these posting facts pass every deal-breaker of this profile?

    facts:   still_open, open_to_ph, setup, shift, pay_listed, pay_top_php_month   (jobs.FACT_FIELDS)
    profile: profile_vector(wants)
    """
    still_open, open_to_ph, setup, shift, pay_listed, pay_top = facts
    must_be_open_to_ph, night_is_dealbreaker, pay_floor = profile[0], profile[4], profile[5]
    accepts = profile[1:4]                                   # Remote, Hybrid, Onsite: codes 0, 1, 2
    return bool(
        still_open
        and not (must_be_open_to_ph and open_to_ph == 0)     # 0 is No; Unclear (2) stays
        and (setup == 3 or accepts[setup])                   # 3 is Unclear
        and not (night_is_dealbreaker and shift == 1)        # 1 is Night
        and not (pay_listed and pay_top < pay_floor)
    )
