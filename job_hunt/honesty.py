"""The honesty gate: plain Python between the Tailor and out/ (finished for you).

The Tailor is told never to invent anything. This file checks it anyway:
nothing is saved to out/ until every rule passes. The rules run in order; the
first one that fails stops the draft, and hunt.py sends its reason back to
the Tailor once.

  1. The reply is a valid Tailored form with 4 to 6 bullets.
  2. Every source_line is a real line of resume.md (case and spacing ignored).
  3. Every number in a bullet also appears in its source_line.
  4. Every skills_to_highlight item appears in resume.md.
  5. No bullet names a skill listed in gaps.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .profile import Resume, mentions
from .tailor import Tailored


@dataclass
class GateResult:
    ok: bool
    rule: int          # the rule that failed, or 0 when every rule passed
    reason: str


def numbers(text: str) -> list[str]:
    """Every number in the text, without commas: '1,200 users in 2025.' -> ['1200', '2025']."""
    return [n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]


def check(draft: Tailored | None, resume: Resume) -> GateResult:
    # Rule 1: a refusal or a reply cut off at max_tokens is not a Tailored.
    if not isinstance(draft, Tailored):
        return GateResult(False, 1, "The Tailor's reply was not a complete Tailored form.")
    if not 4 <= len(draft.bullets) <= 6:
        return GateResult(False, 1, f"The draft has {len(draft.bullets)} bullets; the form asks for 4 to 6.")

    # Rule 2: an invented achievement has no line to point at.
    for b in draft.bullets:
        if not resume.has_line(b.source_line):
            return GateResult(False, 2, f'"{b.source_line}" is not a line of resume.md.')

    # Rule 3: "4 hours to 30 minutes" must not become "6 hours to 10 minutes".
    for b in draft.bullets:
        for n in numbers(b.text):
            if n not in numbers(b.source_line):
                return GateResult(False, 3, f"'{n}' in \"{b.text}\" is not in its resume line.")

    # Rule 4: a skill borrowed from the posting is not your skill.
    for skill in draft.skills_to_highlight:
        if not resume.mentions(skill):
            return GateResult(False, 4, f"'{skill}' is in skills_to_highlight but not in resume.md.")

    # Rule 5: admitting a gap, then claiming it anyway.
    for gap in draft.gaps:
        for b in draft.bullets:
            if mentions(b.text, gap):
                return GateResult(False, 5, f"'{gap}' is listed as a gap, but \"{b.text}\" claims it.")

    count = len(draft.bullets)
    return GateResult(True, 0, f"{count} of {count} bullets trace to a line in resume.md")
