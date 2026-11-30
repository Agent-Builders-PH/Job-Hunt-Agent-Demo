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
    # TODO 5: the six rules. Each rule that applies adds one reason; any reason drops the job.
    # Unclear never drops a job.
    #
    # What to do: delete the raise line at the bottom of this function, and write the rules in
    # its place. Each line starts with 4 spaces, like this comment (8 under an if). MODULE.md
    # section 6 has the finished function: the def line and the docstring are already here,
    # so paste only the lines under the docstring.
    #
    #   rule             when it applies                                              the reason to add
    #   Closed           not job.still_open                                           "closed"
    #   Not open to PH   wants.must_be_open_to_ph and job.open_to_ph == "No"          "not open to PH"
    #   Setup            job.setup != "Unclear" and job.setup not in wants.setup      f"{job.setup.lower()}, not {' or '.join(wants.setup).lower()}"
    #   Night shift      wants.no_night_shift and job.shift == "Night"                "night shift"
    #   Pay floor        top = monthly_php(job); top and top < wants.pay_floor_php_month
    #                                                                                 "below your pay floor" when job.pay_currency == "PHP",
    #                                                                                 else f"{job.pay_currency} pay below floor"
    #   Red flag         each flag in job.red_flags, unless is_injection_flag(flag)   f"red flag: {flag}"
    #
    # The first one, to show the pattern:
    #
    # reasons = []
    # if not job.still_open:
    #     reasons.append("closed")
    # ...                                 # the other five rules, the same way
    # return reasons
    raise NotImplementedError("TODO 5: write deal_breakers in job_hunt/score.py")


def fit_score(job: Job, resume: Resume, wants: Wants) -> tuple[int, list[str]]:
    """How well a job that passed the deal-breakers fits: (score from 0 to 100, reasons)."""
    # TODO 6: four parts that add up to 100. Return (round(points), reasons).
    #
    # What to do: delete the raise line at the bottom of this function, and write the four parts
    # in its place. Each line starts with 4 spaces, like this comment (8 under an if). MODULE.md
    # section 6 has the finished function: the def line and the docstring are already here,
    # so paste only the lines under the docstring.
    #
    #   part         points   how it's earned
    #   Skills       50       found = the post's skills where resume.mentions(skill)
    #                         50 * len(found) / len(job.skills); 0 if the post lists no skills
    #   Pay          20       top = monthly_php(job): 20 if top >= wants.pay_floor_php_month; 10 if pay isn't listed (top is 0)
    #   Setup        15       15 if job.setup in wants.setup; 7 if it is "Unclear"
    #   Experience   15       short = job.years_required - wants.years_experience: 15 if short <= 0; 7 if short <= 1; else 0
    #
    # Two reasons go in the list, because the shortlist prints them:
    #   "+ " + ", ".join(found[:3]) + " on your resume"                               when any skill was found
    #   f"- wants {job.years_required:g} yrs, you list {wants.years_experience:g}"    when you are short on years
    raise NotImplementedError("TODO 6: write fit_score in job_hunt/score.py")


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
