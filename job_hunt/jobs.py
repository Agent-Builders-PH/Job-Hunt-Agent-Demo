"""Your saved jobs: the Job record, jobs.json, de-duplication and pay conversion.

Plain Python, no AI. You don't need to edit this.

Claude fills in a form for every posting (tools.py). This file turns that form
into a Job, keeps the jobs of the last hunt in data/jobs.json, merges the same
job seen on two links, and does every bit of money math, so no peso figure
ever comes from the model.

    monthly_php(job)    hourly x HOURS_PER_MONTH, yearly / 12, USD x USD_TO_PHP
    facts(job)          the six numbers a proof makes public (Phase 3)
    job.downgrade(f)    a field nobody could back up becomes Unclear, never a guess
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import asdict, dataclass, field, fields
from urllib.parse import urlsplit

from . import settings

SETUPS = ["Remote", "Hybrid", "Onsite", "Unclear"]
OPEN_TO_PH = ["Yes", "No", "Unclear"]
SHIFTS = ["Day", "Night", "Flexible", "Unclear"]
CURRENCIES = ["PHP", "USD", "Other", "None"]
PERIODS = ["hour", "month", "year", "None"]

# The fields Claude must back up with a quote, in the order they are checked.
GROUNDED_FIELDS = ("title", "setup", "open_to_ph", "shift", "pay", "status")

# The red flag that is shown but never drops a job (HUNT_RULES, rule 8).
INJECTION_FLAG = "contains instructions to AI"

# The six posting facts, in the exact order and codes a proof uses (Phase 3).
# The codes are written out one by one: they are NOT the order of the lists above.
FACT_FIELDS = ("still_open", "open_to_ph", "setup", "shift", "pay_listed", "pay_top_php_month")
OPEN_TO_PH_CODE = {"No": 0, "Yes": 1, "Unclear": 2}
SETUP_CODE = {"Remote": 0, "Hybrid": 1, "Onsite": 2, "Unclear": 3}
SHIFT_CODE = {"Day": 0, "Night": 1, "Flexible": 2, "Unclear": 3}


RATE_HELP = ("USD_TO_PHP is not set. Paste the day's rate the host shares into .env, "
             "for example USD_TO_PHP=56, then run it again.")


class RateError(ValueError):
    """A dollar amount needs converting and USD_TO_PHP is not set."""


# --------------------------------------------------------------------------- comparing text

def norm(text: str) -> str:
    """Make two spellings of the same words compare equal.

    Lower case, single spaces, one kind of dash, one kind of quote mark, and
    PHP, P and ₱ treated alike:

        'PHP 80,000 – 100,000'   'php 80,000 - 100,000'
        '₱80,000 - 100,000'      'php 80,000 - 100,000'
        'P80,000  -  100,000'    'php 80,000 - 100,000'
    """
    t = str(text).lower()
    t = re.sub(r"[‐-―−]", "-", t)             # every dash becomes a hyphen
    t = re.sub(r"[‘’]", "'", t)                    # curly quotes become straight ones
    t = re.sub(r"[“”]", '"', t)
    t = re.sub(r"₱|\bphp(?=\s*\d)|\bphp\b|\bp(?=\s?\d)", " php ", t)
    return " ".join(t.split())


def slug(text: str) -> str:
    """'Bituin Labs Junior AI Engineer' -> 'bituin-labs-junior-ai-engineer'."""
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")


# A setup tag that job boards add to the end of a title: "(Remote)", "| REMOTE", "- Hybrid", "[WFH]".
_SETUP_TAG = re.compile(r"\s*[(\[|\-]\s*(remote|hybrid|on-?site|wfh|work from home)\s*[)\]]?\s*$")


def title_key(title: str) -> str:
    """The title as the duplicate check compares it: normalized, without a trailing setup tag.

    'AI/ML Engineer | REMOTE' and 'AI/ML Engineer' are one job posted on two boards.
    """
    key = norm(title)
    while (shorter := _SETUP_TAG.sub("", key)) != key and shorter:
        key = shorter
    return key


def host(url: str) -> str:
    """'https://careers.bituin-labs.example.com/jobs/1' -> 'careers.bituin-labs.example.com'."""
    return (urlsplit(str(url).strip()).hostname or "").lower()


def same_page(url: str) -> str:
    """One spelling per page: no spaces, no #fragment, no trailing slash."""
    return str(url).strip().split("#")[0].rstrip("/")


def posting_id(url: str) -> str:
    """The posting's id in the registry (Phase 3): sha256 of the URL exactly as saved."""
    return "0x" + hashlib.sha256(str(url).encode("utf-8")).hexdigest()


def title_hash(title: str) -> str:
    """How a title is registered (Phase 3): sha256 of norm(title)."""
    return "0x" + hashlib.sha256(norm(title).encode("utf-8")).hexdigest()


def is_injection_flag(flag: str) -> bool:
    """Is this red flag the note that the page tried to instruct the AI? The wording may vary a little."""
    return "instructions to ai" in norm(flag)


def own_page(company: str, url: str) -> bool:
    """Does this link look like the employer's own site? True when the company's name is in the host.

    'Bituin Labs' is in careers.bituin-labs.example.com, and not in www.trabaho-board.example.com.
    This is a guess from the address, used only to pick which copy of a duplicate to show.
    It proves nothing about who wrote the page: that is Phase 3's job.
    """
    name = re.sub(r"\b(inc|corp|co|ltd|llc|company|corporation)\b\.?", "", str(company).lower())
    name = re.sub(r"[^a-z0-9]", "", name)
    return bool(name) and name in re.sub(r"[^a-z0-9]", "", host(url))


# --------------------------------------------------------------------------- one job

@dataclass
class Job:
    """One saved posting: exactly what save_job recorded, plus what code noticed about it."""

    url: str                    # the posting's own URL, exactly as read
    title: str
    company: str
    setup: str                  # Remote | Hybrid | Onsite | Unclear
    open_to_ph: str             # Yes | No | Unclear
    shift: str                  # Day | Night | Flexible | Unclear
    pay_listed: bool
    pay_min: float
    pay_max: float
    pay_currency: str           # PHP | USD | Other | None
    pay_period: str             # hour | month | year | None
    skills: list[str]
    years_required: float
    still_open: bool
    red_flags: list[str]
    evidence: dict[str, str]    # one exact quote per GROUNDED_FIELDS name; "" when the page doesn't say
    id: str = ""                # a stable name for files: bituin-labs-junior-ai-engineer
    links: list[str] = field(default_factory=list)        # every link this job was seen on; url is the one shown
    notes: list[str] = field(default_factory=list)        # what code noticed, e.g. a repost that disagrees
    downgraded: list[str] = field(default_factory=list)   # fields a check marked Unclear ("check this")

    def __post_init__(self) -> None:
        self.id = self.id or slug(f"{self.company} {self.title}")
        self.links = self.links or [self.url]
        self.evidence = {name: str((self.evidence or {}).get(name, "")) for name in GROUNDED_FIELDS}

    @property
    def posting_id(self) -> str:
        return posting_id(self.url)

    @property
    def title_hash(self) -> str:
        return title_hash(self.title)

    @property
    def key(self) -> tuple[str, str]:
        """Two postings with the same key are the same job: company and title, normalized (title_key)."""
        return norm(self.company), title_key(self.title)

    def claims(self, name: str) -> bool:
        """Does the job state something for this field? Unclear, 'pay not listed' and 'still open' claim nothing."""
        if name == "pay":
            return self.pay_listed
        if name == "status":
            return not self.still_open
        return getattr(self, name) != "Unclear"

    def downgrade(self, name: str) -> None:
        """A field nobody could back up loses its value. It becomes Unclear, never a guess."""
        if name == "pay":
            self.pay_listed, self.pay_min, self.pay_max = False, 0.0, 0.0
            self.pay_currency = self.pay_period = "None"
        elif name == "status":
            # There is no "maybe closed": a closed sign nobody can back up is not believed,
            # and the job is shown with "check this" instead of being dropped.
            self.still_open = True
        elif name in ("title", "setup", "open_to_ph", "shift"):
            setattr(self, name, "Unclear")
        else:
            raise ValueError(f"{name} is not one of {', '.join(GROUNDED_FIELDS)}")
        if name not in self.downgraded:
            self.downgraded.append(name)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> Job:
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


# --------------------------------------------------------------------------- pay, in code

def peso(amount: float) -> str:
    """80000 -> 'PHP 80,000', the way job posts print it."""
    return f"PHP {amount:,.0f}"


def monthly_php(job: Job, amount: float | None = None) -> int:
    """The top of the pay range in whole pesos a month. 0 when no pay is listed.

    Written for members: the model never does currency math.

        hourly pay x HOURS_PER_MONTH        USD 5 an hour x 160 x 56 = PHP 44,800
        yearly pay / 12
        USD x USD_TO_PHP

    Pass `amount` to convert another figure on the same terms (the bottom of the range).
    Pay in a currency other than PHP or USD can't be compared, so it also gives 0.
    """
    if amount is None:
        amount = max(job.pay_min, job.pay_max)
    if not job.pay_listed or amount <= 0:
        return 0
    if job.pay_currency not in ("PHP", "USD") or job.pay_period not in ("hour", "month", "year"):
        return 0
    if job.pay_period == "hour":
        amount = amount * settings.HOURS_PER_MONTH
    elif job.pay_period == "year":
        amount = amount / 12
    if job.pay_currency == "USD":
        if not settings.USD_TO_PHP:
            raise RateError(RATE_HELP)
        amount = amount * settings.USD_TO_PHP
    return int(amount + 0.5)  # whole pesos, halves rounded up


def pay_text(job: Job) -> str:
    """'PHP 80,000-100,000/mo', 'USD 4-5/hr (PHP 44,800/mo)' or 'pay not listed (check this)'."""
    if not job.pay_listed or max(job.pay_min, job.pay_max) <= 0:
        return "pay not listed (check this)"
    low, high = sorted(a for a in (job.pay_min, job.pay_max) if a > 0)[0], max(job.pay_min, job.pay_max)
    amount = f"{low:,.0f}-{high:,.0f}" if low != high else f"{high:,.0f}"
    per = {"hour": "/hr", "month": "/mo", "year": "/yr"}.get(job.pay_period, "")
    if job.pay_currency == "PHP" and job.pay_period == "month":
        return f"PHP {amount}/mo"
    top = monthly_php(job)
    if not top:
        return f"{amount}{per} in another currency (check this)"
    return f"{job.pay_currency} {amount}{per} ({peso(top)}/mo)"


def facts(job: Job) -> list[int]:
    """The six posting facts, in FACT_FIELDS order: what a proof makes public (Phase 3)."""
    top = monthly_php(job)
    return [
        1 if job.still_open else 0,
        OPEN_TO_PH_CODE[job.open_to_ph],
        SETUP_CODE[job.setup],
        SHIFT_CODE[job.shift],
        1 if top else 0,
        top,
    ]


# --------------------------------------------------------------------------- jobs.json

def load() -> list[Job]:
    if not settings.JOBS_JSON.exists():
        return []
    return [Job.from_dict(d) for d in json.loads(settings.JOBS_JSON.read_text(encoding="utf-8"))]


def save(jobs: list[Job]) -> None:
    settings.JOBS_JSON.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps([j.to_dict() for j in jobs], indent=2, ensure_ascii=False)
    settings.JOBS_JSON.write_text(text + "\n", encoding="utf-8")


def start_run() -> None:
    """A new hunt starts with no saved jobs and no pages read."""
    shutil.rmtree(settings.PAGES_DIR, ignore_errors=True)
    for old in (settings.JOBS_JSON, settings.SHORTLIST_JSON):
        old.unlink(missing_ok=True)
    save([])


def saves_this_run() -> int:
    """How many save_job calls were accepted: every link of every job (a merged job has two)."""
    return sum(len(job.links) for job in load())


# --------------------------------------------------------------------------- the pages read this run

def _page_file(url: str):
    return settings.PAGES_DIR / f"{hashlib.sha256(same_page(url).encode('utf-8')).hexdigest()[:16]}.txt"


def remember_page(url: str, text: str) -> None:
    """Keep the text of a page the Hunter read. save_job and the Tailor both look it up here."""
    settings.PAGES_DIR.mkdir(parents=True, exist_ok=True)
    _page_file(url).write_text(text, encoding="utf-8")


def page_read(url: str) -> str | None:
    """The text of that page if it was read this run, else None."""
    path = _page_file(url)
    return path.read_text(encoding="utf-8") if path.exists() else None


# --------------------------------------------------------------------------- no duplicates

def _differences(main: Job, other: Job) -> list[str]:
    """What the other copy says that the main one doesn't, in words."""
    said = []
    if pay_text(other) != pay_text(main) and other.pay_listed:
        said.append(pay_text(other))
    for name, label in (("setup", "setup"), ("shift", "shift"), ("open_to_ph", "open to PH")):
        theirs = getattr(other, name)
        if theirs != "Unclear" and theirs != getattr(main, name):
            said.append(f"{label}: {theirs}")
    return said


def add(job: Job) -> tuple[str, Job]:
    """Add one job to jobs.json. Returns ('saved' | 'same' | 'merged', the job as stored).

    The same company and title on two links is one job that keeps both links.
    When the two copies disagree, the employer's own page is the one shown and
    the other copy is written down in notes, whichever was saved first.
    """
    jobs = load()
    for i, old in enumerate(jobs):
        if same_page(job.url) in {same_page(link) for link in old.links}:
            return "same", old
        if old.key != job.key:
            continue
        main, other = old, job
        if own_page(job.company, job.url) and not own_page(old.company, old.url):
            main, other = job, old
        said = _differences(main, other)
        if said and own_page(main.company, main.url):
            main.notes.append(f"a repost on {host(other.url)} says {'; '.join(said)}; "
                              "the employer's own page says otherwise")
        elif said:
            main.notes.append(f"another copy on {host(other.url)} says {'; '.join(said)}; "
                              f"the one shown is from {host(main.url)}")
        main.links = [main.url] + [link for link in old.links + job.links if link != main.url]
        main.notes += [n for n in other.notes if n not in main.notes]
        jobs[i] = main
        save(jobs)
        return "merged", main
    jobs.append(job)
    save(jobs)
    return "saved", job
