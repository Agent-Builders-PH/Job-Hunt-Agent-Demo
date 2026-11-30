"""Your profile: me/resume.md and me/wants.json. You don't need to edit this.

    resume.md    plain Markdown, ONE CLAIM PER LINE. A line is the unit of truth:
                 the honesty gate matches every tailored bullet against these lines.
    wants.json   what "fit" means for you. Code reads it; the model never decides
                 a deal-breaker.

The repo ships a sample person (Ana Reyes). Replace both files with your own
before you hunt for real. check.py always reads the copy in me/sample/, so
changing your own files never breaks a check.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import settings
from .jobs import SETUPS, norm, peso


class ProfileError(ValueError):
    """resume.md or wants.json is missing or can't be used. The message says what to fix."""


def mentions(text: str, phrase: str) -> bool:
    """Is this skill or phrase in the text as whole words? Case and spacing are ignored.

    'Git' is in 'Python, Git, SQL' and not in 'GitHub'; 'RAG' is not in 'storage'.
    """
    wanted = norm(phrase)
    return bool(wanted) and re.search(rf"(?<![a-z0-9]){re.escape(wanted)}(?![a-z0-9])", norm(text)) is not None


# --------------------------------------------------------------------------- resume.md

def _claim(line: str) -> str:
    """'- Built a RAG chatbot' -> 'Built a RAG chatbot'; '## Skills' -> 'Skills'."""
    return re.sub(r"^\s*(?:[-*+]\s+|#+\s*)", "", line).strip()


@dataclass
class Resume:
    text: str
    lines: list[str] = field(default_factory=list)   # every non-empty line, without its '- ' or '#'

    def has_line(self, line: str) -> bool:
        """Is this one of the resume's own lines? Case, spacing and the leading '- ' are ignored."""
        wanted = norm(_claim(line))
        return bool(wanted) and wanted in {norm(mine) for mine in self.lines}

    def mentions(self, phrase: str) -> bool:
        return mentions(self.text, phrase)

    def summary(self) -> str:
        """What the Hunter needs to pick search words: the headline and the skills lines."""
        skills, in_skills = [], False
        for raw in self.text.splitlines():
            if raw.lstrip().startswith("#"):
                in_skills = "skill" in raw.lower()
            elif in_skills and raw.strip():
                skills.append(_claim(raw))
        head = self.lines[0] if self.lines else ""
        return head + ("\nSkills: " + "; ".join(skills) if skills else "")


def read_resume(text: str) -> Resume:
    return Resume(text=text, lines=[c for c in map(_claim, text.splitlines()) if c])


def load_resume(path: Path | None = None) -> Resume:
    path = Path(path or settings.RESUME_MD)
    if not path.exists():
        raise ProfileError(f"No {path.name} in me/. Copy me/sample/{path.name} there, then make it yours.")
    resume = read_resume(path.read_text(encoding="utf-8"))
    if len(resume.lines) < 3:
        raise ProfileError("me/resume.md is almost empty. Write one claim per line, each starting with '- '.")
    return resume


# --------------------------------------------------------------------------- wants.json

@dataclass
class Wants:
    role: str
    search_terms: list[str]
    setup: list[str]                    # the setups you accept: Remote, Hybrid, Onsite
    must_be_open_to_ph: bool
    pay_floor_php_month: int            # whole pesos a month
    deal_breakers: list[str]
    years_experience: float

    @property
    def no_night_shift(self) -> bool:
        """True when 'night shift' is one of your deal-breakers."""
        return any(norm(d) == "night shift" for d in self.deal_breakers)

    def headline(self) -> str:
        """'Junior AI Engineer | Remote, PH OK | PHP 60,000+/mo | no night shift'."""
        where = " or ".join(self.setup) + (", PH OK" if self.must_be_open_to_ph else "")
        parts = [self.role, where, f"{peso(self.pay_floor_php_month)}+/mo"]
        if self.no_night_shift:
            parts.append("no night shift")
        return " | ".join(parts)


def read_wants(raw: dict) -> Wants:
    try:
        wants = Wants(
            role=str(raw["role"]).strip(),
            search_terms=[str(t) for t in raw.get("search_terms") or [raw["role"]]],
            setup=[str(s).strip().capitalize() for s in raw["setup"]],
            must_be_open_to_ph=bool(raw["must_be_open_to_ph"]),
            pay_floor_php_month=int(float(raw["pay_floor_php_month"])),
            deal_breakers=[str(d) for d in raw.get("deal_breakers", [])],
            years_experience=float(raw.get("years_experience", 0)),
        )
    except KeyError as e:
        raise ProfileError(f"me/wants.json is missing {e}. See me/sample/wants.json for every key.") from e
    except (TypeError, ValueError) as e:
        raise ProfileError(f"me/wants.json has a value of the wrong kind: {e}") from e
    accepted = [s for s in SETUPS if s != "Unclear"]
    if not wants.setup or any(s not in accepted for s in wants.setup):
        raise ProfileError(f'"setup" in me/wants.json must list one or more of {", ".join(accepted)}.')
    return wants


def load_wants(path: Path | None = None) -> Wants:
    path = Path(path or settings.WANTS_JSON)
    if not path.exists():
        raise ProfileError(f"No {path.name} in me/. Copy me/sample/{path.name} there, then make it yours.")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ProfileError(f"me/wants.json is not valid JSON (line {e.lineno}): {e.msg}.") from e
    return read_wants(raw)
