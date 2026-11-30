"""Paths and settings shared by every file. You don't need to edit this."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# Claude Sonnet 5.5, the same model as Episode 2.
MODEL = os.getenv("HUNT_MODEL", "claude-sonnet-5-5")

# cached: the Hunter reads the 10 sample posts in postings/ (no searches; the same posts for everyone)
# live:   the Hunter searches and reads the real web with Claude's web search and web fetch
SEARCH_MODE = os.getenv("SEARCH_MODE", "cached").strip().lower()


def _number(name: str) -> float | None:
    """A number from .env, or None when the line is empty or not a number."""
    try:
        value = float(os.getenv(name, "").strip().replace(",", ""))
    except ValueError:
        return None
    return value if value > 0 else None


# Pay conversion is plain code (jobs.monthly_php). The host shares the day's dollar rate.
USD_TO_PHP = _number("USD_TO_PHP")               # None until you paste it into .env
HOURS_PER_MONTH = _number("HOURS_PER_MONTH") or 160.0

# Your profile: what "fit" means for you.
ME_DIR = ROOT / "me"
RESUME_MD = ME_DIR / "resume.md"
WANTS_JSON = ME_DIR / "wants.json"

# The 10 fictional job posts that cached mode reads.
POSTINGS_DIR = ROOT / "postings"
INDEX_JSON = POSTINGS_DIR / "index.json"

# check.py points these at a scratch folder so tests never touch your real files.
DATA_DIR = Path(os.getenv("HUNT_DATA_DIR", ROOT / "data"))
JOBS_JSON = DATA_DIR / "jobs.json"               # every job the Hunter saved in the last hunt
PAGES_DIR = DATA_DIR / "pages"                   # the text of each page the Hunter read
SHORTLIST_JSON = DATA_DIR / "shortlist.json"     # the ranked list that --tailor N picks from
OUT_DIR = ROOT / "out"                           # tailored resumes

MAX_JOBS = 10                                    # the Hunter may save at most 10 jobs a hunt

# Phase 3: checking proofs on Prismochain Glassnet (job_hunt/chain.py).
# cached: replay the answers Glassnet gave for the sample proofs, saved in chain_cache/ (no network)
# live:   ask Glassnet itself with free read-only calls: no key, no wallet
CHAIN_MODE = os.getenv("CHAIN_MODE", "cached").strip().lower()
GLASSNET_RPC_URL = os.getenv("GLASSNET_RPC_URL", "").strip()     # empty: the address in chain.json

CHAIN_JSON = ROOT / "chain.json"                 # where the two contracts live, and the pinned profile commitment
CHAIN_CACHE = ROOT / "chain_cache" / "glassnet.json"             # the recorded answers that cached mode replays
EMPLOYERS_JSON = ROOT / "employers.json"         # company -> its chain addresses; and the community curator's
PROOFS_DIR = ROOT / "proofs"                     # one proof file per proven job: proofs/<job id>.json
SAMPLE_WANTS_JSON = ME_DIR / "sample" / "wants.json"             # the profile the sample proofs were made for

# Host only: python hunt.py --curate writes the last hunt's real jobs here, for prover/curate.py.
CURATED_JSON = Path(os.getenv("HUNT_CURATED_JSON", ROOT / "prover" / "curated_postings.json"))
