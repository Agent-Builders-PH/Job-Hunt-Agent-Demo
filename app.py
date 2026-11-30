"""The Job Hunt Agent in your browser. You don't need to edit this file.

    python app.py            # then open http://127.0.0.1:8767

A small local web page on top of hunt.py: see your wants, run the hunt, watch
the four steps (Hunter, gate, score, proof), read the ranked shortlist with
each job's proof badge, open the page the agent read, and tailor your resume
bullets to one match. It uses the same code as the command line, so in the
template it shows exactly which TODO the pipeline stops at. After you finish
a TODO, stop the app (Ctrl+C) and start it again.

Plain Python standard library: no web framework to install. It listens on
127.0.0.1 only, so nobody else on the Wi-Fi can reach it.
"""
from __future__ import annotations

import importlib
import json
import mimetypes
import os
import re
import sys
import threading
import traceback
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from job_hunt import jobs, profile, settings

ROOT = Path(__file__).resolve().parent
UI = ROOT / "ui" / "index.html"
PORT = int(os.getenv("HUNT_PORT", "8767"))
ASSET_TYPES = {".png", ".svg", ".ico", ".webp"}
POSTING_TYPES = {".txt"}
MAX_BODY = 16 * 1024                 # a request here is a match number and a short note
MAX_NOTE = 500
LOCK = threading.Lock()              # one run at a time: a hunt rewrites data/, and each run costs money
RUNNING = ""                         # "hunt" or "tailor" while the lock is held
LAST: dict = {}                      # the last hunt of this session: its page data, and which shortlist.json it wrote
TOLD: set[str] = set()               # load problems already printed in the terminal

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# The four steps hunt.py reports, and who does each one. Code does the fixed
# steps; the model does the judgment.
STEPS = (
    (1, "model", "Hunter", "Claude searches, reads each post and saves what it read, with a quote for every field."),
    (2, "code", "Gate", "Read before save, every quote found on the page, the same job on two links merged."),
    (3, "code", "Score", "Your deal-breakers drop a job. The fit score ranks the rest. The model has no vote."),
    (4, "code", "Proof", "Nothing is shown as proven unless its proof checks out."),
)


class BadRequest(Exception):
    """The page sent something the app can't use. The message goes back as JSON."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def clean(text: str) -> str:
    """An error message for the page: the folder this repo lives in is nobody's business."""
    return str(text).replace(str(ROOT), ".").replace(str(ROOT).replace("\\", "/"), ".")


def friendly(e: Exception) -> str:
    if isinstance(e, NotImplementedError):  # the template: the message names the TODO
        return clean(e)
    return clean(f"{type(e).__name__}: {e}")


def shown(path: Path) -> str:
    """'me/resume.md': a file's name as the page prints it, never the full path."""
    try:
        return Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return Path(path).name


def load_hunt():
    """hunt.py, loaded when it is first needed: (the module, '') or (None, what went wrong).

    Loading it here and not at the top means the page still opens while one of
    the files behind hunt.py is half-written, and says which file to fix.
    """
    try:
        importlib.invalidate_caches()
        return importlib.import_module("hunt"), ""
    except Exception as e:
        if isinstance(e, SyntaxError):
            what = f"SyntaxError in {Path(e.filename or 'a file').name}, line {e.lineno}: {e.msg}"
        else:
            what = friendly(e)
        problem = f"hunt.py can't be loaded yet. {what}. Fix it, save, and reload this page."
        if problem not in TOLD:  # the details go to the terminal once, not on every reload
            TOLD.add(problem)
            traceback.print_exc()
        return None, problem


def teller(said: list[str]):
    """A say() that keeps each line for the page and still prints it in the terminal."""
    def say(message="") -> None:
        said.append(str(message))
        print(message)
    return say


# --------------------------------------------------------------------------- what the page shows

def me() -> dict:
    """Your wants and your resume, as the strip at the top of the page."""
    out, problems = {"wants": None, "resume": None, "problem": ""}, []
    try:
        wants = profile.load_wants()
        out["wants"] = {
            "file": shown(settings.WANTS_JSON),
            "role": wants.role,
            "setup": wants.setup,
            "must_be_open_to_ph": wants.must_be_open_to_ph,
            "pay_floor": f"{jobs.peso(wants.pay_floor_php_month)} a month",
            "deal_breakers": wants.deal_breakers,
            "years_experience": wants.years_experience,
            "search_terms": wants.search_terms,
            "headline": wants.headline(),
        }
    except profile.ProfileError as e:
        problems.append(clean(e))
    try:
        resume = profile.load_resume()
        out["resume"] = {
            "file": shown(settings.RESUME_MD),
            "headline": resume.lines[0],
            "lines": len(resume.lines),
            "text": resume.text,
        }
    except profile.ProfileError as e:
        problems.append(clean(e))
    out["problem"] = " ".join(problems)
    return out


def sample_posts() -> list[dict]:
    """postings/index.json: the 10 sample posts that cached mode reads."""
    try:
        return json.loads(settings.INDEX_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def idle_steps() -> list[dict]:
    return [{"n": n, "who": who, "name": name, "about": about, "state": "waiting", "said": "", "details": []}
            for n, who, name, about in STEPS]


def steps_from(said: list[str]) -> list[dict]:
    """Sort the lines hunt.py printed under the step they belong to.

    A line like '2. Gate: 10 saved, ...' opens step 2; the indented lines
    after it are its details. The run is not streamed, so the page reveals
    the steps one after another when the whole answer arrives.
    """
    steps, current = idle_steps(), None
    for line in said:
        opens = re.match(r"([1-4])\.\s+(.*)", line)
        if opens:
            current = steps[int(opens.group(1)) - 1]
            current["state"], current["said"] = "done", opens.group(2)
        elif current is not None and line.strip():
            current["details"].append(re.sub(r"^\s*(->\s*)?", "", line))
    return steps


def pay_of(job) -> str:
    try:
        return jobs.pay_text(job)
    except jobs.RateError:  # dollars on the page and no USD_TO_PHP in .env
        return "pay in USD (set USD_TO_PHP to convert it)"


def job_json(job) -> dict:
    return {
        "id": job.id,
        "title": job.title,
        "company": job.company,
        "url": job.url,
        "host": jobs.host(job.url),
        "links": [{"url": link, "host": jobs.host(link)} for link in job.links],
        "setup": job.setup,
        "shift": job.shift,
        "open_to_ph": job.open_to_ph,
        "pay": pay_of(job),
        "pay_listed": job.pay_listed,
        "skills": job.skills,
        "years_required": job.years_required,
    }


def chain_words(hunt, name: str, *args) -> str:
    """A line from the chain helpers hunt.py uses (when a record was confirmed, where the answers
    came from), or '' when Phase 3 is not there yet. Reached through hunt.py, like everything else."""
    try:
        return str(getattr(hunt.chain, name)(*args))
    except Exception:
        return ""


def confirmed_text(hunt, m) -> str:
    """'Dec 3 2:02 PM': when the employer last confirmed the posting, as the command line prints it."""
    try:
        return chain_words(hunt, "when", datetime.fromisoformat(m.confirmed_at)) if m.confirmed_at else ""
    except (AttributeError, TypeError, ValueError):
        return ""


def on_chain(hunt, m) -> dict:
    """Where the record behind a proof was written: the hashes the chain gave, and their explorer links.

    Only for a badge that names a registrant. Every link is built by chain.tx_link or chain.address_link,
    from chain.json's explorer and a hash or address the chain answered with, never from a proof file.
    """
    shown = bool(getattr(m, "registrant", ""))
    address = str(getattr(m, "registrant_address", "")) if shown else ""
    registered = str(getattr(m, "registered_tx", "")) if shown else ""
    confirmed = str(getattr(m, "confirmed_tx", "")) if shown else ""
    return {
        "registrant_address": address,
        "registrant_link": chain_words(hunt, "address_link", address) if address else "",
        "registered_tx": registered,
        "registered_link": chain_words(hunt, "tx_link", registered) if registered else "",
        "confirmed_tx": confirmed,
        "confirmed_link": chain_words(hunt, "tx_link", confirmed) if confirmed else "",
    }


def match_json(hunt, number: int, m) -> dict:
    """One job on the shortlist. The warning lines are the ones the command line prints."""
    job = m.job
    labels = dict(getattr(hunt, "LABELS", ()))
    in_order = lambda names: [labels[n] for n in labels if n in names] + [n for n in names if n not in labels]
    warnings = [{"kind": "noticed", "text": note} for note in job.notes]
    if any(jobs.is_injection_flag(flag) for flag in job.red_flags):
        warnings.append({"kind": "injection", "text": "posting text tried to give the agent instructions (ignored)"})
    unclear = hunt.check_these(job)
    if unclear:
        warnings.append({"kind": "unclear", "text": f"not stated on the page: {', '.join(unclear)} (check this)"})
    return {
        **job_json(job),
        "number": number,                                           # the N in --tailor N; 0 for a job that was removed
        "score": m.score,
        "reasons": list(m.reasons),
        "badge": str(m.badge),
        "reason": str(getattr(m, "reason", "")),                     # the proof check's own sentence
        "registrant": str(getattr(m, "registrant", "")),             # who registered the posting
        "curated": bool(getattr(m, "curated", False)),               # the registrant is the community curator, not the employer
        "confirmed": confirmed_text(hunt, m),                        # and when the employer last confirmed it
        **on_chain(hunt, m),                                         # the transactions behind it, as explorer links
        "proven": in_order(m.proven),                                # the fields a proof backs up, as the command line lists them
        "unproven": in_order(getattr(m, "unproven", [])),            # the fields it contradicts
        "proof_notes": [str(note) for note in m.notes],              # what else the proof check has to say
        "reposts": [{"url": str(r.get("url", "")), "host": jobs.host(str(r.get("url", ""))),
                     "badge": str(r.get("badge", "")), "reason": str(r.get("reason", "")),
                     "tx": str(r.get("tx", "")), "link": chain_words(hunt, "tx_link", str(r.get("tx", "")))}
                    for r in getattr(m, "reposts", [])],             # the job's other links, what their check said, and who registered it
        "quoted": [] if m.proven else hunt.quoted_fields(job),       # quotes found on the page: checked, not proven
        "warnings": warnings,
    }


def dropped_json(dropped: list) -> list[dict]:
    """The dropped jobs, grouped by their first reason, in the order the command line tallies them."""
    groups: dict[str, list[dict]] = {}
    for d in dropped:
        groups.setdefault(d.reasons[0], []).append({**job_json(d.job), "reasons": list(d.reasons)})
    return [{"reason": reason, "jobs": found} for reason, found in groups.items()]


def hunt_page(hunt, out, said: list[str]) -> dict:
    """Everything the page draws after a hunt."""
    return {
        "source": "run",
        "status": out.status,
        "reply": clean(out.reply),
        "hint": clean(out.reply) if out.status == "todo" else "",   # the template: which TODO is next
        "headline": out.wants.headline() if out.wants else "",
        "steps": steps_from(said),
        "said": said,
        "counts": {"saved": out.saved, "merged": out.merged, "kept": len(out.shortlist), "dropped": len(out.dropped)},
        "shortlist": [match_json(hunt, n, m) for n, m in enumerate(out.shortlist, 1)],
        "rejected": [match_json(hunt, 0, m) for m in getattr(out, "rejected", [])],   # removed by step 4
        "proof_note": chain_words(hunt, "route_note"),              # cached proofs: when recorded, what is simulated
        "dropped": dropped_json(out.dropped),
        "unread": list(out.unread),
        "skipped": [{"url": url, "why": why} for url, why in out.skipped],
        "hunter_reply": out.hunter_reply,
    }


def stamp() -> int | None:
    """Which shortlist.json is on disk right now (when it was written), or None."""
    try:
        return settings.SHORTLIST_JSON.stat().st_mtime_ns
    except OSError:
        return None


def last_hunt(hunt) -> dict | None:
    """The hunt to show when the page loads.

    A hunt run in this session is shown whole. After a restart, or after
    python hunt.py in the terminal, only what the app keeps on disk is left:
    the ranked shortlist in data/shortlist.json.
    """
    if "page" in LAST and LAST.get("stamp") == stamp():
        return LAST["page"]
    try:
        shortlist = hunt.load_shortlist()
    except Exception:  # a file that is half-written or from an older version
        traceback.print_exc()
        return None
    if not shortlist:
        return None
    return {
        "source": "saved",
        "status": "ok",
        "reply": "",
        "hint": "",
        "headline": "",
        "steps": idle_steps(),
        "said": [],
        "counts": {"kept": len(shortlist)},
        "shortlist": [match_json(hunt, n, m) for n, m in enumerate(shortlist, 1)],
        "rejected": [],
        "proof_note": chain_words(hunt, "route_note"),
        "dropped": None,                # not kept on disk: run the hunt to see them
        "unread": [],
        "skipped": [],
        "hunter_reply": "",
    }


def state() -> dict:
    hunt, problem = load_hunt()
    data = {
        "mode": settings.SEARCH_MODE,
        "model": settings.MODEL,
        "running": RUNNING,
        "problem": problem,
        "rate_help": "" if settings.USD_TO_PHP else f"{jobs.RATE_HELP} Restart the app after you change .env.",
        "me": me(),
        "samples": [{"file": p.get("file", ""), "title": p.get("title", ""), "company": p.get("company", ""),
                     "host": jobs.host(p.get("url", ""))} for p in sample_posts()]
                   if settings.SEARCH_MODE != "live" else [],
        "steps": idle_steps(),
        "hunt": None,
    }
    if RUNNING:  # a run is rewriting data/ right now: show what this session already has
        data["hunt"] = LAST.get("page")
    elif hunt is not None:
        data["hunt"] = last_hunt(hunt)
    return data


# --------------------------------------------------------------------------- the page a job came from

def page_text(url: str) -> tuple[str | None, str]:
    """The text the agent read at this URL, and where the app found it."""
    text = jobs.page_read(url)
    if text is not None:
        return text, "read in the last hunt, kept in data/pages/"
    post = next((p for p in sample_posts() if jobs.same_page(p.get("url", "")) == jobs.same_page(url)), None)
    if post is not None:
        return sample_text(post), f"postings/{Path(post['file']).name}"
    return None, ""


def sample_text(post: dict) -> str | None:
    file = settings.POSTINGS_DIR / Path(str(post.get("file", ""))).name
    if file.suffix.lower() not in POSTING_TYPES or not file.is_file():
        return None
    return file.read_text(encoding="utf-8")


def posting(query: dict) -> dict:
    """GET /api/posting?id=<job id>&link=<n>, or ?file=<a file named in postings/index.json>."""
    def one(name: str) -> str:
        return unquote((query.get(name) or [""])[0]).strip()

    if one("file"):
        # Only a file that index.json names can be opened, never any other path.
        name = Path(one("file")).name
        post = next((p for p in sample_posts() if p.get("file") == name), None)
        text = sample_text(post) if post else None
        if text is None:
            raise BadRequest("That is not one of the sample posts in postings/.", 404)
        # flagged: did the last hunt's Hunter flag this page for talking to the agent?
        here = jobs.same_page(post.get("url", ""))
        flagged = any(jobs.is_injection_flag(flag) for j in saved_jobs()
                      if here in {jobs.same_page(link) for link in j.links} for flag in j.red_flags)
        return {"id": "", "title": post.get("title", ""), "company": post.get("company", ""), "url": post.get("url", ""),
                "host": jobs.host(post.get("url", "")), "link": 0,
                "links": [{"url": post.get("url", ""), "host": jobs.host(post.get("url", ""))}],
                "source": f"postings/{name}", "text": text, "quotes": [], "flagged": flagged}

    job = next((j for j in saved_jobs() if j.id == one("id")), None)
    if job is None:
        raise BadRequest("That job is not in the last hunt. Run the hunt again.", 404)
    try:
        link = int(one("link") or 0)
    except ValueError:
        raise BadRequest("link is a number: 0 for the page shown, 1 for the other copy.") from None
    if not 0 <= link < len(job.links):
        raise BadRequest(f"That job was seen on {len(job.links)} link(s).", 404)
    text, source = page_text(job.links[link])
    if text is None:
        raise BadRequest("The text of that page was not kept. Run the hunt again to read it.", 404)
    labels = {"open_to_ph": "PH OK", "status": "status"}
    quotes = [{"field": labels.get(name, name), "quote": quote}
              for name, quote in job.evidence.items() if quote.strip()] if link == 0 else []
    return {"id": job.id, "title": job.title, "company": job.company, "url": job.links[link],
            "host": jobs.host(job.links[link]), "link": link,
            "links": [{"url": url, "host": jobs.host(url)} for url in job.links],
            "source": source, "text": text, "quotes": quotes,
            "flagged": any(jobs.is_injection_flag(flag) for flag in job.red_flags)}


def saved_jobs() -> list:
    """Every job of the last hunt: the saved ones (kept and dropped), then the shortlist as ranked."""
    found = []
    try:
        found += jobs.load()
    except (OSError, ValueError, TypeError):
        pass
    hunt, _ = load_hunt()
    if hunt is not None:
        try:
            found += [m.job for m in hunt.load_shortlist()]
        except Exception:
            pass
    return found


# --------------------------------------------------------------------------- tailoring

def tailor_page(done, number: int, note: str | None, said: list[str]) -> dict:
    """Everything the page draws after a tailoring run: the gate's verdict, the retry, the bullets."""
    caught = [re.match(r"Honesty gate: rule (\d+) failed\. (.*)", line) for line in said]
    first = next((m for m in caught if m), None)
    data = {
        "status": done.status,                                      # saved | not_saved | error
        "reply": clean(done.reply),
        "number": number,
        "note": note or "",
        "job": job_json(done.match.job) if done.match else None,
        "tries": done.tries,
        "said": said,
        # The first draft is gone once the Tailor answers again; the gate's reason for stopping it is what stays.
        "first_try": {"rule": int(first.group(1)), "reason": first.group(2)} if first and done.tries > 1 else None,
        "gate": {"ok": done.gate.ok, "rule": done.gate.rule, "reason": done.gate.reason} if done.gate else None,
        "draft": None,
        "saved_as": f"out/{done.path.name}" if done.path else "",
    }
    if done.draft is not None:
        try:
            resume = profile.load_resume()
        except profile.ProfileError:
            resume = None
        data["draft"] = {
            "bullets": [{"text": b.text, "source_line": b.source_line,
                         "on_resume": bool(resume and resume.has_line(b.source_line))} for b in done.draft.bullets],
            "skills_to_highlight": list(done.draft.skills_to_highlight),
            "gaps": list(done.draft.gaps),
            "cover_line": done.draft.cover_line,
        }
    return data


# --------------------------------------------------------------------------- the web server

class Handler(BaseHTTPRequestHandler):
    timeout = 30  # a request that stops halfway frees its thread instead of holding it forever

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass

    def send(self, body: bytes, ctype: str, code: int = 200) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, code: int = 200) -> None:
        self.send(json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", code)

    def send_error(self, code, message=None, explain=None):  # a request Python itself refused: still JSON
        self.close_connection = True
        self.send_json({"error": message or "bad request"}, code)

    def drain(self, n: int) -> None:
        """Read and throw away up to 1 MB of a body that is too big, so the browser
        gets the answer and not a dropped connection."""
        left = min(n, 1024 * 1024)
        self.connection.settimeout(2)
        try:
            while left > 0:
                chunk = self.rfile.read(min(65536, left))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def body_json(self) -> dict:
        # The app is bound to 127.0.0.1, but a web page somewhere else can still point your browser
        # at it. A plain form can't send JSON, so this keeps another site from starting a paid run.
        if "application/json" not in (self.headers.get("Content-Type") or "").lower():
            raise BadRequest("Send JSON (Content-Type: application/json).", 415)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0:
            self.close_connection = True
            raise BadRequest("Content-Length must be a whole number.")
        if n > MAX_BODY:
            self.drain(n)
            self.close_connection = True
            raise BadRequest(f"That request is too big. This app takes at most {MAX_BODY // 1024} KB.", 413)
        try:
            raw = self.rfile.read(n)
        except OSError:  # the body stopped arriving (the timeout above): nothing to run
            self.close_connection = True
            raise BadRequest("The request stopped halfway. Try again.", 408) from None
        try:
            data = json.loads(raw or b"{}")
        except (ValueError, UnicodeDecodeError):
            raise BadRequest("That request was not valid JSON.") from None
        if not isinstance(data, dict):
            raise BadRequest("Send a JSON object, like {\"number\": 1}.")
        return data

    def answer(self, route) -> None:
        """Run one route. Show the problem on the page, and the details in the terminal."""
        try:
            route()
        except BadRequest as e:
            self.send_json({"error": str(e)}, e.code)
        except Exception as e:
            traceback.print_exc()
            self.send_json({"error": friendly(e), "todo": isinstance(e, NotImplementedError)}, 500)

    # GET ---------------------------------------------------------------
    def do_GET(self):
        self.answer(self.get)

    def get(self):
        url = urlparse(self.path)
        if url.path in ("/", "/index.html"):
            return self.send(UI.read_bytes(), "text/html; charset=utf-8")
        if url.path == "/api/state":
            return self.send_json(state())
        if url.path == "/api/posting":
            return self.send_json(posting(parse_qs(url.query)))
        if url.path.startswith("/assets/"):
            file = ROOT / "assets" / Path(unquote(url.path)).name
            if file.suffix.lower() in ASSET_TYPES and file.is_file():
                return self.send(file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream")
        self.send_json({"error": "not found"}, 404)

    # POST --------------------------------------------------------------
    def do_POST(self):
        routes = {"/api/hunt": self.hunt, "/api/tailor": self.tailor, "/api/mode": self.mode}
        route = routes.get(urlparse(self.path).path)
        if route is None:
            return self.send_json({"error": "not found"}, 404)
        self.answer(lambda: route(self.body_json()))

    def not_allowed(self):
        self.send_json({"error": "This app answers GET and POST only."}, 405)

    do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = not_allowed

    def run_locked(self, what: str, work):
        """One run at a time. A second click while the first is running gets a plain answer, not a second bill."""
        global RUNNING
        if not LOCK.acquire(blocking=False):
            raise BadRequest(f"A {RUNNING or 'run'} is still going. Wait for it to finish.", 409)
        RUNNING = what
        try:
            return work()
        finally:
            RUNNING = ""
            LOCK.release()

    def mode(self, req: dict):
        """The Search switch in the page header: the sample posts (cached) or the real web (live).

        It changes this run of the app only. .env keeps its SEARCH_MODE, so the app starts in that
        mode again next time. Not while a hunt or a tailoring is running.
        """
        wanted = req.get("mode")
        if wanted not in ("cached", "live"):
            raise BadRequest('mode is "cached" (the 10 sample posts) or "live" (the real web).')
        if not LOCK.acquire(blocking=False):
            raise BadRequest(f"A {RUNNING or 'run'} is still going. Switch when it ends.", 409)
        try:
            settings.SEARCH_MODE = wanted     # the Hunter reads it when it is built, so the next hunt uses it
        finally:
            LOCK.release()
        print(f"Search switched to {wanted} from the page (until the app restarts; .env is unchanged)")
        self.send_json(state())

    def need_hunt(self):
        hunt, problem = load_hunt()
        if hunt is None:
            raise BadRequest(problem, 500)
        return hunt

    def hunt(self, req: dict):
        hunt = self.need_hunt()

        def work() -> dict:
            said: list[str] = []
            page = hunt_page(hunt, hunt.hunt_jobs(say=teller(said)), said)
            LAST.update(page=page, stamp=stamp())
            return page

        self.send_json(self.run_locked("hunt", work))

    def tailor(self, req: dict):
        number, note = req.get("number"), req.get("note")
        if type(number) is not int:  # True is an int in Python; 1.5 and "1" are not match numbers
            raise BadRequest("Pick a match first: number is a whole number, like 1.")
        if note is not None and not isinstance(note, str):
            raise BadRequest("The note is a sentence of plain text.")
        note = (note or "").strip() or None
        if note and len(note) > MAX_NOTE:
            raise BadRequest(f"Keep the note under {MAX_NOTE} characters.")
        hunt = self.need_hunt()

        def work() -> dict:
            shortlist = hunt.load_shortlist()
            if not shortlist:
                raise BadRequest("There is no shortlist yet. Run the hunt first.")
            if not 1 <= number <= len(shortlist):
                raise BadRequest(f"There is no match number {number}. Pick 1 to {len(shortlist)}.")
            if req.get("id") and req["id"] != shortlist[number - 1].job.id:  # a hunt ran since the page was drawn
                raise BadRequest("The shortlist changed since this page loaded. Reload the page, then pick the match again.", 409)
            said: list[str] = []
            return tailor_page(hunt.tailor_job(number, note, say=teller(said)), number, note, said)

        self.send_json(self.run_locked("tailor", work))


def main() -> None:
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"Port {PORT} is already in use. Is the app already running? "
              "To use another port, set HUNT_PORT to a free one (for example 8770) and start it again.")
        sys.exit(1)
    url = f"http://127.0.0.1:{PORT}"
    print(f"Job Hunt Agent is running at {url}  (SEARCH_MODE={settings.SEARCH_MODE}, model {settings.MODEL})")
    print("Press Ctrl+C to stop.")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
