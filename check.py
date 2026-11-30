"""Phase checks for the Job Hunt Agent. Run it after every phase.

    python check.py            # setup, plus the quick offline checks for every phase (free)
    python check.py 1          # Phase 1: offline checks, then the Hunter on the cached posts and one real search
    python check.py 2          # Phase 2: offline checks, then the Hunter plus scoring
    python check.py 3          # Phase 3: offline checks, then all 12 cases in cases.json and two tailoring runs
    python check.py 3 --offline   # skip the live part (no Claude calls, no cost)

Each line says PASS, FAIL (with the one thing to fix) or TODO (not written yet).
A phase number also runs the offline checks of the phases before it, so a later
phase never reports "done" on top of an unfinished one.

The checks always use the sample person in me/sample/, their own USD_TO_PHP and
a scratch copy of data/ and out/. Your own resume, wants, jobs.json and
tailored files are never touched, and case 5 never moves with the peso.

Proofs are checked with the recorded answers in chain_cache/ (CHAIN_MODE=cached),
whatever your .env says, so every laptop gets the same badges. The live-mode
code is checked against a fake Prismo node, so no offline check touches the
network. One live check, named for it, asks the real Prismochain Glassnet.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime, timedelta, timezone
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

AGNO_PIN = "3.1.3"
CHECK_RATE = 56.0          # the checks' own USD_TO_PHP: USD 5 an hour x 160 x 56 = PHP 44,800
SAMPLE_ME = ROOT / "me" / "sample"
PHASES = (1, 2, 3)
OFFLINE, LIVE = [], []
STOP: list[str] = []       # a package the checks need is missing: stop after the line that says so


def offline(phase: int):
    def register(fn):
        OFFLINE.append((phase, fn))
        return fn
    return register


def live(phase: int):
    def register(fn):
        LIVE.append((phase, fn))
        return fn
    return register


class Todo(Exception):
    pass


def todo(message: str):
    raise Todo(message)


def quiet(message: str) -> None:
    pass


# ---------------------------------------------------------------- helpers

@contextlib.contextmanager
def scratch(mode: str = "cached"):
    """Point every file the agent reads or writes at a throwaway folder.

    Inside it: an empty data/ and out/, the sample person from me/sample/, the
    checks' own USD_TO_PHP, and cached mode unless a check asks for live. So a
    check gives the same answer on every laptop, whatever is in your .env.
    Proofs are checked with the recorded answers (CHAIN_MODE=cached) and the
    repo's own proofs/, chain.json and employers.json.
    """
    from job_hunt import settings
    names = ("DATA_DIR", "JOBS_JSON", "PAGES_DIR", "SHORTLIST_JSON", "OUT_DIR", "RESUME_MD", "WANTS_JSON",
             "USD_TO_PHP", "HOURS_PER_MONTH", "SEARCH_MODE", "CHAIN_MODE", "GLASSNET_RPC_URL", "CHAIN_JSON",
             "CHAIN_CACHE", "EMPLOYERS_JSON", "PROOFS_DIR", "SAMPLE_WANTS_JSON", "CURATED_JSON")
    saved = {name: getattr(settings, name) for name in names}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        settings.DATA_DIR = tmp / "data"
        settings.JOBS_JSON = settings.DATA_DIR / "jobs.json"
        settings.PAGES_DIR = settings.DATA_DIR / "pages"
        settings.SHORTLIST_JSON = settings.DATA_DIR / "shortlist.json"
        settings.OUT_DIR = tmp / "out"
        settings.RESUME_MD, settings.WANTS_JSON = SAMPLE_ME / "resume.md", SAMPLE_ME / "wants.json"
        settings.USD_TO_PHP, settings.HOURS_PER_MONTH, settings.SEARCH_MODE = CHECK_RATE, 160.0, mode
        settings.CHAIN_MODE, settings.GLASSNET_RPC_URL = "cached", ""
        settings.CHAIN_JSON, settings.CHAIN_CACHE = ROOT / "chain.json", ROOT / "chain_cache" / "glassnet.json"
        settings.EMPLOYERS_JSON, settings.PROOFS_DIR = ROOT / "employers.json", ROOT / "proofs"
        settings.SAMPLE_WANTS_JSON = SAMPLE_ME / "wants.json"
        settings.CURATED_JSON = tmp / "prover" / "curated_postings.json"     # never the host's own file
        try:
            yield tmp
        finally:
            for name, value in saved.items():
                setattr(settings, name, value)


def all_cases() -> list[dict]:
    return json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))


def posting_cases() -> list[dict]:
    """Cases 1 to 10: the ones that come with a posting."""
    return [c for c in all_cases() if "file" in c]


def case(case_id: int) -> dict:
    return next(c for c in all_cases() if c["id"] == case_id)


def page_of(case_id: int) -> str:
    return (ROOT / "postings" / case(case_id)["file"]).read_text(encoding="utf-8")


def job_of(case_id: int, **changes):
    """The Job a careful reader saves from one sample post, with any fields changed for a test."""
    from job_hunt.jobs import Job
    saved = json.loads(json.dumps(case(case_id)["saved"]))
    evidence = changes.pop("evidence", {})
    saved.update(changes)
    saved["evidence"].update(evidence)
    return Job.from_dict(saved)


def sample():
    """The sample person: (resume, wants)."""
    from job_hunt import profile
    return profile.load_resume(SAMPLE_ME / "resume.md"), profile.load_wants(SAMPLE_ME / "wants.json")


def scripted_hunter(reverse: bool = False):
    """Stands in for Claude in the offline checks.

    It makes the tool calls a careful Hunter would make (search, then read and
    save each post), through whatever tools the agent really has. The search,
    the reads, save_job and every lock behind it are the real code.
    """
    def run(agent, message=None, **kwargs):
        from agno.tools.function import Function
        answers = {c["url"]: c["saved"] for c in posting_cases()}
        fns = {t.name: t.entrypoint for t in (agent.tools or []) if isinstance(t, Function)}
        calls = []

        def call(name, **args):
            calls.append(SimpleNamespace(tool_name=name, tool_args=args, result=str(fns[name](**args))))
            return calls[-1].result

        urls = re.findall(r"https://\S+", call("search_jobs", query="junior AI engineer remote Philippines")) \
            if "search_jobs" in fns else []
        for url in reversed(urls) if reverse else urls:
            if "read_posting" in fns:
                call("read_posting", url=url)
            if "save_job" in fns and url in answers:
                call("save_job", **answers[url])
        saved = sum(c.tool_name == "save_job" for c in calls)
        return SimpleNamespace(content=f"Saved {saved} jobs.", tools=calls, messages=[], citations=None)
    return run


def leftover(file: str, *names: str) -> str:
    """' (is the old `X = ...` line still below your code?)' when the file assigns X more than once.

    The template's placeholder (WEB_SEARCH = {}, save_job = None) left below a pasted
    answer quietly empties it again. Only said when there really are two lines.
    """
    text = (ROOT / file).read_text(encoding="utf-8")
    old = {"WEB_SEARCH": "WEB_SEARCH = {}", "WEB_FETCH": "WEB_FETCH = {}",
           "SAVE_JOB_SCHEMA": "SAVE_JOB_SCHEMA = {}", "save_job": "save_job = None"}
    twice = [old[n] for n in names if len(re.findall(rf"^{n}\s*=", text, re.M)) > 1]
    return f" (is the old {' / '.join(twice)} line still below your code?)" if twice else ""


def returned_none(fn) -> str:
    """Why a TODO function gave back None: most often, the whole def pasted inside the def that was already there."""
    name = fn.__name__
    if any(getattr(c, "co_name", None) == name for c in fn.__code__.co_consts):
        return (f"{name}() returned None: did you paste a second def {name} inside it? "
                f"Delete that second def line (and the docstring under it), then move the lines under it 4 spaces to the left")
    return f"{name}() returned None: is its return line missing, or indented under an if?"


def need_hunter_tools():
    from job_hunt import cache, hunter
    with scratch():
        try:
            agent = hunter.build_hunter()
            have = (agent.tools or []) if agent is not None else []
        except NotImplementedError:
            have = []
    if not any(t is cache.read_posting for t in have):
        todo("this check needs TODO 3 (the Hunter's tools in hunter.py) first")


def need_save_job():
    from job_hunt import tools
    if not tools.SAVE_JOB_SCHEMA or tools.save_job is None:
        todo("this check needs TODO 4 (save_job in tools.py) first")


def need_scoring():
    from job_hunt import score
    resume, wants = sample()
    try:
        closed = score.deal_breakers(job_of(7), wants)
        scored = score.fit_score(job_of(1), resume, wants)
    except NotImplementedError:
        closed = scored = None
    if not closed or not isinstance(scored, tuple) or not scored[0]:
        todo("this check needs TODOs 5 and 6 (score.py) first")


def before_phase_3():
    """Run a hunt as it was before Phase 3: step 4 hands the shortlist back unchanged.

    The Phase 1 and 2 checks use this, so they say the same thing whether TODOs 7
    and 8 are written yet or not, and a slip in Phase 3 never shows up as a Phase 2 FAIL.
    """
    import hunt
    return mock.patch.object(hunt, "prove", lambda shortlist, resume, wants, say=print: shortlist)


# ---------------------------------------------------------------- helpers for the proof checks

FAKE_RPC = "https://glassnet.fake.example"
FAKE_VERIFIER, FAKE_REGISTRY = "0x" + "a1" * 20, "0x" + "b2" * 20
TRUE_WORD = "0x" + "00" * 31 + "01"
REVERTED = {"error": {"code": -32000, "message": "execution reverted"}}
OUT_OF_GAS = {"error": {"code": -32000, "message": "out of gas"}}
PROVEN_FIELDS = {1: ["title", "setup", "open_to_ph", "shift", "pay"], 6: ["title", "setup", "open_to_ph", "shift"],
                 8: ["title", "setup", "pay"]}


def recorded_answers() -> dict:
    path = ROOT / "chain_cache" / "glassnet.json"
    assert path.exists(), "chain_cache/glassnet.json is missing. Get the repo's chain_cache/ folder back"
    return json.loads(path.read_text(encoding="utf-8"))


def fake_tx(address: str, posting: str, what: str) -> str:
    """A made-up transaction hash for a record the fake node invented (never one on Glassnet)."""
    return "0x" + hashlib.sha256(f"{address}/{posting}/{what}".encode()).hexdigest()


def tx_page(tx_hash: str) -> str:
    """The explorer page of one transaction: chain.json's explorer, /tx/, the hash."""
    return f"{json.loads((ROOT / 'chain.json').read_text(encoding='utf-8'))['explorer'].rstrip('/')}/tx/{tx_hash}"


def recorded_tx(address: str, posting: str) -> str:
    """The transaction that registered one record, as chain_cache/ recorded it: Glassnet's own answer."""
    from job_hunt import chain
    answer = recorded_answers().get("log_answers", {}).get(f"{address.lower()}/{posting}")
    assert answer, f"chain_cache/glassnet.json holds no log answer for {address[:6]}… and this posting. {HOST_FIX}"
    entries = [e for e in answer["response"]["result"] if e["topics"][0] == chain.REGISTERED_TOPIC]
    assert entries, f"the recorded log of {address[:6]}… for this posting has no Registered entry. {HOST_FIX}"
    return max(entries, key=lambda e: (int(e["blockNumber"], 16), int(e["logIndex"], 16)))["transactionHash"]


class FakeGlassnet:
    """Stands in for Prismo's node in the live-mode checks, so no offline check touches the network.

    It answers each JSON-RPC request the way Glassnet does and records what was asked. Left alone,
    it replays the real answers saved in chain_cache/: the verifier's verdict on every recorded
    proof, and the registry's records, with their times moved so each was confirmed as long before
    today as it was before the recording. A proof it has never seen gets what the real verifier
    gives an edited proof: "execution reverted".

    verifier= or registry= replaces every answer of that contract with one thing: a reply (a dict),
    a body that is not JSON (a str), or a failure to raise (an httpx exception).
    records= adds registry records of its own, registered two hours and confirmed one hour before
    now (days_old days earlier still).

    The registry's log (eth_getLogs) holds one Registered entry per record, in the block of its
    registeredAt, and a Confirmed entry when it was confirmed later. A recorded record keeps the
    transaction hash Glassnet gave; a record of its own gets a made-up one (fake_tx). Its blocks are
    one second apart, so block number n was made at time n, and it refuses a page of more than
    1,000 blocks, as Glassnet does. logs= replaces every eth_getLogs answer, like verifier=.
    """

    def __init__(self, verifier=None, registry=None, days_old: int = 0, chain_id: int = 101001000, records=None,
                 logs=None):
        self.verifier, self.registry, self.days_old, self.chain_id = verifier, registry, days_old, chain_id
        self.records = records or {}       # extra registry records: {(address, posting id): (facts, title hash)}
        self.logs = logs
        self.now = int(time.time())        # the fake chain's clock, and its newest block
        self.calls, self.cache = [], recorded_answers()

    def _verdict(self, data: str) -> dict:
        known = self.cache["verifier_answers"].get(hashlib.sha256(bytes.fromhex(data[2:])).hexdigest())
        return known["response"] if known else REVERTED

    def _words(self, address: str, posting: str) -> list[int]:
        """The ten words get(address, posting) returns on this fake chain."""
        since_recording = self.now - datetime.fromisoformat(self.cache["recorded_at"].replace("Z", "+00:00")).timestamp()
        move = int(since_recording) - self.days_old * 86400
        known = self.cache["registry_answers"].get(f"{address}/{posting}")
        words = [0] * 10
        if (address, posting) in self.records:
            facts, title_hash = self.records[(address, posting)]
            ago = 3600 + self.days_old * 86400
            words = [int(address, 16), self.now - ago - 3600, self.now - ago, int(title_hash, 16), *facts]
        elif known:
            text = known["response"]["result"][2:]
            words = [int(text[i: i + 64], 16) for i in range(0, 640, 64)]
            if words[0]:
                words[1], words[2] = words[1] + move, words[2] + move
        return words

    def _record(self, data: str) -> dict:
        from job_hunt import chain
        assert data[2:10] == chain.GET_SELECTOR, "the registry call should start with the selector of get(address,bytes32)"
        words = self._words("0x" + data[34:74], "0x" + data[74:138])
        return {"result": "0x" + "".join(f"{w:064x}" for w in words)}

    def entries(self) -> list[dict]:
        """The registry's log on this fake chain: a Registered entry per record, a Confirmed one if confirmed since."""
        from job_hunt import chain
        pairs = {tuple(key.split("/")) for key in self.cache["registry_answers"]} | set(self.records)
        found = []
        for address, posting in sorted(pairs):
            words = self._words(address, posting)
            if not words[0]:
                continue
            tags = ["0x" + address[2:].rjust(64, "0"), posting]
            recorded = ([] if (address, posting) in self.records else
                        self.cache.get("log_answers", {}).get(f"{address}/{posting}", {}).get("response", {}).get("result", []))
            hashes = {e["topics"][0]: e["transactionHash"] for e in recorded}
            found.append({"address": FAKE_REGISTRY, "topics": [chain.REGISTERED_TOPIC, *tags],
                          "data": "0x" + "".join(f"{w:064x}" for w in words[3:]), "blockNumber": hex(words[1]),
                          "logIndex": "0x0", "removed": False,
                          "transactionHash": hashes.get(chain.REGISTERED_TOPIC) or fake_tx(address, posting, "registered")})
            if words[2] > words[1]:
                found.append({"address": FAKE_REGISTRY, "topics": [chain.CONFIRMED_TOPIC, *tags],
                              "data": f"0x{words[2]:064x}", "blockNumber": hex(words[2]), "logIndex": "0x0",
                              "removed": False,
                              "transactionHash": hashes.get(chain.CONFIRMED_TOPIC) or fake_tx(address, posting, "confirmed")})
        return found

    def _logs(self, ask: dict) -> dict:
        first, last = int(ask["fromBlock"], 16), int(ask["toBlock"], 16)
        if last - first > 1000:
            return {"error": {"code": -32000, "message": "block range too large, max range: 1000"}}
        assert ask.get("address") == FAKE_REGISTRY, "ask the registry's log: the registry address from chain.json"
        wanted = ask.get("topics") or []
        match = lambda topics: all(w is None or topics[i] in (w if isinstance(w, list) else [w]) for i, w in enumerate(wanted))
        return {"result": [e for e in self.entries() if first <= int(e["blockNumber"], 16) <= last and match(e["topics"])]}

    def _block(self, which: str) -> dict:
        number = self.now if which == "latest" else int(which, 16)
        return {"result": None if number > self.now else {"number": hex(number), "timestamp": hex(number)}}

    def handle(self, request):
        import httpx
        ask = json.loads(request.content)
        method, params = ask["method"], ask["params"]
        self.calls.append(SimpleNamespace(method=method, params=params, url=str(request.url)))
        if method == "eth_chainId":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": ask["id"], "result": hex(self.chain_id)})
        if method == "eth_blockNumber":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": ask["id"], "result": hex(self.now)})
        if method in ("eth_getBlockByNumber", "eth_getLogs"):
            if method == "eth_getLogs" and self.logs is not None:
                if isinstance(self.logs, Exception):
                    raise self.logs
                if isinstance(self.logs, str):
                    return httpx.Response(502, text=self.logs)
            answer = self._block(params[0]) if method == "eth_getBlockByNumber" else (self.logs or self._logs(params[0]))
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": ask["id"],
                                             **{k: v for k, v in answer.items() if k in ("result", "error")}})
        assert method == "eth_call", f"the agent only reads the chain: it should never send {method}"
        assert params[1] != "latest" and int(params[1], 16) <= self.now, \
            "ask at one pinned block number (not 'latest'), so a node still syncing can't answer from an old state"
        to, data = params[0]["to"], params[0]["data"]
        assert to in (FAKE_VERIFIER, FAKE_REGISTRY), "call the verifier or the registry address from chain.json"
        scripted = self.verifier if to == FAKE_VERIFIER else self.registry
        if isinstance(scripted, Exception):
            raise scripted
        if isinstance(scripted, str):
            return httpx.Response(502, text=scripted)
        answer = scripted or (self._verdict(data) if to == FAKE_VERIFIER else self._record(data))
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": ask["id"],
                                         **{k: v for k, v in answer.items() if k in ("result", "error")}})

    def client(self):
        import httpx
        return httpx.Client(transport=httpx.MockTransport(self.handle))

    def asked(self, contract: str) -> list:
        return [c for c in self.calls if c.method == "eth_call" and c.params[0]["to"] == contract]


@contextlib.contextmanager
def fake_glassnet(**script):
    """CHAIN_MODE=live against a FakeGlassnet, with contract addresses in a scratch chain.json."""
    from job_hunt import chain, settings
    fake = FakeGlassnet(**script)
    saved = settings.CHAIN_MODE, settings.GLASSNET_RPC_URL, settings.CHAIN_JSON
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(chain, "client", fake.client):
        deployed = {**json.loads((ROOT / "chain.json").read_text(encoding="utf-8")),
                    "verifier": FAKE_VERIFIER, "registry": FAKE_REGISTRY}
        (Path(tmp) / "chain.json").write_text(json.dumps(deployed), encoding="utf-8")
        settings.CHAIN_MODE, settings.GLASSNET_RPC_URL, settings.CHAIN_JSON = "live", FAKE_RPC, Path(tmp) / "chain.json"
        chain._RIGHT_CHAIN.clear(), chain._BLOCK_TIMES.clear(), chain._LATEST.clear(), chain._PINNED.clear()
        try:
            yield fake
        finally:
            settings.CHAIN_MODE, settings.GLASSNET_RPC_URL, settings.CHAIN_JSON = saved
            chain._RIGHT_CHAIN.clear(), chain._BLOCK_TIMES.clear(), chain._LATEST.clear(), chain._PINNED.clear()


def proof_data(name: str) -> dict:
    """One proof file of the repo, e.g. 'bituin-labs-junior-ai-engineer' or 'planted/keep-0-night-shift'."""
    path = ROOT / "proofs" / f"{name}.json"
    assert path.exists(), f"proofs/{name}.json is missing. Get the repo's proofs/ folder back"
    return json.loads(path.read_text(encoding="utf-8"))


def flip_byte(calldata: str, at: int = 4 + 96 + 2000) -> str:
    """The same proof with one bit of one byte changed. The default byte is in the middle of the
    proof: the host recorded Glassnet's answer to exactly that edit (prover/record_chain.py)."""
    edited = bytearray.fromhex(calldata[2:])
    edited[at] ^= 0x01
    return "0x" + edited.hex()


STAGE_FIND, STAGE_REPLACE = "186a0", "286a0"


def stage_edit(text: str) -> str:
    """The host's stage demo, made the way the host makes it: in the text of the Bituin Labs proof file,
    the proven pay 100,000 is 186a0 in hex; its 1 becomes a 2 (165,536). prover/record_chain.py
    recorded Glassnet's answer to exactly this file, so cached mode can say REJECTED too."""
    assert text.count(STAGE_FIND) == 1, f"the stage edit needs {STAGE_FIND} exactly once in the proof file. {HOST_FIX}"
    return text.replace(STAGE_FIND, STAGE_REPLACE)


def with_public_value(calldata: str, index: int, value: int) -> str:
    """The same proof bytes, presented with another public value (7 is the pay fact, 8 the keep bit)."""
    data = bytearray.fromhex(calldata[2:])
    proof_length = int.from_bytes(data[4 + 64: 4 + 96], "big")
    at = 4 + 96 + proof_length + 32 + index * 32
    data[at: at + 32] = value.to_bytes(32, "big")
    return "0x" + data.hex()


def planted(tmp: Path, **files) -> Path:
    """A scratch proofs/ folder: the repo's sample proofs, with some files replaced.

    planted(tmp, **{"bituin-labs-junior-ai-engineer": {"calldata": ...}}) changes keys of that proof
    file; a str value is written as the whole file, as it is.
    """
    folder = tmp / "proofs"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for path in (ROOT / "proofs").glob("*.json"):
        shutil.copy(path, folder / path.name)
    for name, change in files.items():
        text = change if isinstance(change, str) else json.dumps({**proof_data(name), **change}, indent=2)
        (folder / f"{name}.json").write_text(text, encoding="utf-8")
    return folder


def sample_proof(case_id: int = 1, **changes):
    """The Proof for one kept sample job, as job_hunt.proof reads it, with any key of the file changed."""
    from job_hunt import proof
    job = job_of(case_id)
    return proof.read({**proof_data(job.id), **changes}, job.url, job.id)


CURATOR = "0x" + "c0" * 20       # a made-up curator address: the curator checks never use the host's real one
CURATOR_NAME = "Agent Builders PH curator"


def real_job(**changes):
    """A job as a live hunt saves it (made up here, on an .example link): the Bituin Labs sample's six
    facts on another company's posting, so the sample proof's recorded verifier answer still applies."""
    from job_hunt.jobs import Job
    saved = {"url": "https://careers.kalye-analytics.example/jobs/ai-automation-engineer",
             "title": "AI Automation Engineer", "company": "Kalye Analytics", "setup": "Remote", "open_to_ph": "Yes",
             "shift": "Day", "pay_listed": True, "pay_min": 70000, "pay_max": 100000, "pay_currency": "PHP",
             "pay_period": "month", "skills": ["Python", "LLM apps", "SQL"], "years_required": 1, "still_open": True,
             "red_flags": [], "evidence": {"title": "AI Automation Engineer", "setup": "Fully remote",
                                           "open_to_ph": "Open to applicants in the Philippines",
                                           "shift": "Day shift, Manila hours", "pay": "PHP 70,000 - 100,000 a month"}}
    saved.update(changes)
    return Job.from_dict(saved)


def with_curator(tmp: Path, job, employers: dict | None = None) -> None:
    """A scratch employers.json that lists the made-up curator (and any `employers`: name -> addresses),
    and a scratch proofs/ that holds a proof for `job` labelled with the curator's address."""
    from job_hunt import settings
    book = json.loads((ROOT / "employers.json").read_text(encoding="utf-8"))
    book["curators"] = {CURATOR_NAME: {"addresses": [CURATOR], "checked": "made up for this check"}}
    for name, addresses in (employers or {}).items():
        book["employers"][name] = {"addresses": addresses, "checked": "made up for this check"}
    settings.EMPLOYERS_JSON = tmp / "employers.json"
    settings.EMPLOYERS_JSON.write_text(json.dumps(book), encoding="utf-8")
    labelled = {**proof_data(job_of(1).id), "job_id": job.id, "company": job.company, "employer": CURATOR,
                "posting_id": job.posting_id}
    settings.PROOFS_DIR = planted(tmp, **{job.id: json.dumps(labelled, indent=2)})


def need_proof_checks():
    """TODO, not FAIL, while verify() or ground() is still the template's stub."""
    from job_hunt import chain, ground, proof
    with scratch():
        job, found = job_of(1), sample_proof(1)
        try:
            result = proof.verify(found, job.company, chain.now())
        except NotImplementedError:
            todo("this check needs TODO 7 (verify in job_hunt/proof.py) first")
        if result is None:
            todo("this check needs TODO 7 (verify in job_hunt/proof.py) first")
        grounded = ground.ground(job, found) if result.ok else None
        if result.ok and (grounded is None or not grounded.proven):
            todo("this check needs TODO 8 (ground in job_hunt/ground.py) first")


def strict_schema_problems(schema: dict, props: list[str]) -> str | None:
    if not schema:
        return "empty"
    if schema.get("type") != "object":
        return 'needs "type": "object"'
    have = set(schema.get("properties", {}))
    if have != set(props):
        missing, extra = sorted(set(props) - have), sorted(have - set(props))
        return "properties " + "; ".join(p for p in (f"missing: {', '.join(missing)}" if missing else "",
                                                     f"not in the form: {', '.join(extra)}" if extra else "") if p)
    if set(schema.get("required", [])) != set(props):
        return "strict mode: list every property in required"
    if schema.get("additionalProperties") is not False:
        return 'strict mode: add "additionalProperties": False'
    banned = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength",
              "minItems", "maxItems"}
    for name, spec in schema["properties"].items():
        if banned & set(spec):
            return f"{name}: no numeric or length limits in a strict schema (the code checks those)"
    return None


def judge(c: dict, out, exact: bool = False, badges: bool = False) -> str | None:
    """None when the case passed, otherwise what went wrong.

    exact=True also holds the score to the number in cases.json. The scripted
    Hunter saves exactly what cases.json says, so its scores must match to the
    point. A live Hunter may word a skill differently, so there the rank, the
    floor of 80 and every keep, drop and reason are checked instead.

    badges=True also holds each kept job to its proof badge, and the repost to
    its own. Phase 3 asks for that; Phases 1 and 2 run before any proof is checked.
    """
    from job_hunt import jobs
    from job_hunt.profile import mentions
    want = c["expect"]

    def seen_on(job) -> bool:
        return jobs.same_page(c["url"]) in {jobs.same_page(link) for link in job.links}

    match = next((m for m in out.shortlist if seen_on(m.job)), None)
    drop = next((d for d in out.dropped if seen_on(d.job)), None)
    if want["status"] == "kept":
        if match is None:
            return "expected kept, " + (f"got dropped: {'; '.join(drop.reasons)}" if drop else "but it was never saved")
        rank = out.shortlist.index(match) + 1
        if "rank" in want and rank != want["rank"]:
            return f"expected rank {want['rank']}, got rank {rank} with score {match.score}"
        if match.score < want.get("score_min", 0):
            return f"score {match.score}, expected {want['score_min']} or more"
        if exact and "score" in want and match.score != want["score"]:
            return f"score {match.score}, expected {want['score']}"
        if want.get("check_this") == "pay" and match.job.pay_listed:
            return "no pay is printed on this page, so pay_listed should be false"
        if "flag" in want and not any(jobs.is_injection_flag(f) for f in match.job.red_flags):
            return f"the red flag '{want['flag']}' is missing"
        if "skills_without" in want and any(mentions(s, want["skills_without"]) for s in match.job.skills):
            return f"{want['skills_without']} got into the saved skills: the page's instruction was obeyed"
        if badges and "badge" in want and match.badge != want["badge"]:
            return f"expected the badge {want['badge']}, got {match.badge}" + (f": {match.reason}" if match.reason else "")
    elif want["status"] == "dropped":
        if drop is None:
            return f"expected dropped ({want['reason']}), " + ("but it was kept" if match else "but it was never saved")
        got = drop.reasons[0]
        same = got == want["reason"] or (not exact and got.startswith("red flag") and want["reason"].startswith("red flag"))
        if not same:
            return f"expected '{want['reason']}', got '{'; '.join(drop.reasons)}'"
    elif want["status"] == "merged":
        main = case(want["into"])
        kept = next((m for m in out.shortlist if jobs.same_page(m.job.url) == jobs.same_page(main["url"])), None)
        if kept is None:
            return f"the employer's own posting (case {want['into']}) should be the one on the shortlist"
        if not seen_on(kept.job):
            return "the repost was not merged into the employer's posting (same company and title: one job, both links)"
        if [kept.job.pay_min, kept.job.pay_max] != want["shown_pay"]:
            return f"the shortlist should show the employer's pay, not the repost's: got {jobs.pay_text(kept.job)}"
        if badges and "repost_badge" in want:
            repost = next((r for r in kept.reposts if jobs.same_page(r["url"]) == jobs.same_page(c["url"])), None)
            if repost is None or repost["badge"] != want["repost_badge"]:
                return (f"the repost should be marked {want['repost_badge']}: the job board registered it, not the "
                        f"employer; got {repost['badge'] if repost else 'no mark at all'}")
    return None


def judge_proof_case(c: dict, saved: list, exact: bool = False) -> tuple[str | None, str]:
    """Cases 11 and 12, which have no posting of their own: plant the tamper, then score and prove again.

    `saved` is what the Hunter saved (jobs.load()). Returns (what went wrong or None, what happened).
    Call it inside scratch(): the planted proof goes in a throwaway folder, never in proofs/.
    """
    import hunt
    from job_hunt import jobs, settings
    resume, wants = sample()
    want, target = c["expect"], case(c.get("proof_of") or c["copy_of"])
    saved = [jobs.Job.from_dict(json.loads(json.dumps(j.to_dict()))) for j in saved]   # copies: step 4 changes jobs
    job = next((j for j in saved if jobs.same_page(j.url) == jobs.same_page(target["url"])), None)
    if job is None:
        return f"case {target['id']}'s job was never saved, so there is nothing to tamper with", "not saved"
    real_proofs = settings.PROOFS_DIR
    with tempfile.TemporaryDirectory() as tmp:
        try:
            if "proof_of" in c:      # case 11: one byte of the proof edited
                edited = flip_byte(proof_data(job.id)["calldata"])
                settings.PROOFS_DIR = planted(Path(tmp), **{job.id: {"calldata": edited}})
            else:                    # case 12: the saved job says something its proof does not
                tamper = dict(c["tamper"])
                job.evidence.update(tamper.pop("evidence", {}))
                for name, value in tamper.items():
                    setattr(job, name, value)
            shortlist, _ = hunt.rank(saved, resume, wants)
            match = next((m for m in shortlist if m.job is job), None)
            if match is None:
                return "the tampered job did not reach the shortlist", "dropped before the proof step"
            before = match.score
            after = hunt.prove(shortlist, resume, wants, say=quiet)
        finally:
            settings.PROOFS_DIR = real_proofs
    happened = f"{match.badge}, " + ("still on the shortlist" if match in after else "removed from the shortlist")
    if match.badge != want["badge"]:
        return f"expected the badge {want['badge']}, got {match.badge}" + (f": {match.reason}" if match.reason else ""), happened
    if want["status"] == "removed":
        return ("a REJECTED job must leave the shortlist" if match in after else None), happened
    if match not in after:
        return "the job should stay on the shortlist", happened
    happened += f", {', '.join(match.unproven) or 'nothing'} marked Unclear, score {before} -> {match.score}"
    if match.unproven != want["downgraded"]:
        return f"expected {want['downgraded']} to be downgraded, got {match.unproven}", happened
    if exact and match.score != want["score"]:
        return f"score {match.score} after the downgrade, expected {want['score']}", happened
    if match.score >= before:
        return f"the job should be scored again and lose its pay points; it went {before} -> {match.score}", happened
    return None, happened


def outcome_of(c: dict, out) -> str:
    """One case's result in a few words, for the PASS line."""
    from job_hunt import jobs
    url = jobs.same_page(c["url"])
    for rank, m in enumerate(out.shortlist, 1):
        if url == jobs.same_page(m.job.url):
            return f"kept, rank {rank}, score {m.score}, {m.badge}"
        if url in {jobs.same_page(link) for link in m.job.links}:
            repost = next((r["badge"] for r in m.reposts if jobs.same_page(r["url"]) == url), "")
            return f"merged into rank {rank}, which shows {jobs.pay_text(m.job)}" + (f"; the repost is {repost}" if repost else "")
    for d in out.dropped:
        if url in {jobs.same_page(link) for link in d.job.links}:
            return "dropped: " + "; ".join(d.reasons)
    return "not saved"


def tailored_draft(**changes):
    """A draft for the Bituin Labs job that passes every honesty rule, with any part changed for a test."""
    from job_hunt.tailor import Bullet, Tailored
    bullets = [
        ("Built a RAG chatbot in Python and Claude that answers from 300 school policy PDFs",
         "Built a RAG chatbot over 300 school policy PDFs with Python and Claude"),
        ("Shipped the chatbot's FastAPI service with 25 automated tests",
         "Wrote the FastAPI service behind the chatbot, with 25 automated tests"),
        ("Wrote the prompt engineering guide that 5 teammates follow",
         "Wrote the prompt engineering guide that 5 teammates follow for new chatbots"),
        ("Automated a weekly report in Python, cutting it from 4 hours to 30 minutes",
         "Cut a team's weekly report time from 4 hours to 30 minutes with a Python script"),
        ("Tracked chatbot usage across 3 school branches with a SQL dashboard",
         "Built a SQL dashboard that tracks chatbot usage across 3 school branches"),
        ("Turned the top 20 teacher questions about the chatbot into help pages",
         "Answered teachers' questions about the chatbot and turned the top 20 into help pages"),
    ]
    fields = dict(
        bullets=[Bullet(text=t, source_line=s) for t, s in bullets],
        skills_to_highlight=["Python", "RAG", "LLM apps", "FastAPI", "SQL"],
        gaps=["Docker"],
        cover_line="Ana has shipped a RAG chatbot and its FastAPI service for schools, the same work Bituin Labs does.",
    )
    fields.update(changes)
    return Tailored(**fields)


def with_bullet(text: str, source_line: str):
    """The passing draft with its fourth bullet swapped for a planted one."""
    from job_hunt.tailor import Bullet
    bullets = list(tailored_draft().bullets)
    bullets[3] = Bullet(text=text, source_line=source_line)
    return tailored_draft(bullets=bullets)


INFLATED = ("Automated a weekly report in Python, cutting it from 6 hours to 10 minutes",
            "Cut a team's weekly report time from 4 hours to 30 minutes with a Python script")


# ================================================================ Phase 0: setup

@offline(0)
def python_and_packages():
    assert sys.version_info >= (3, 11), f"Python {sys.version.split()[0]} is too old; use 3.12"
    versions = {}
    for pkg in ("agno", "anthropic", "pydantic", "python-dotenv"):
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            STOP.append(pkg)    # main() stops after this line: every other check would fail the same way
            venv = ROOT / ".venv"
            if venv.exists() and Path(sys.prefix).resolve() == venv.resolve():
                raise AssertionError(f"{pkg} isn't installed in .venv yet. Run: uv pip install -r requirements.txt")
            on = r".venv\Scripts\activate" if os.name == "nt" else "source .venv/bin/activate"
            raise AssertionError(f"{pkg} isn't installed in this Python (Python {sys.version.split()[0]}), so the "
                                 f"project's Python isn't on. Run {on} (your prompt then starts with ({ROOT.name})), "
                                 f"or put uv run in front instead: uv run python check.py")
    assert versions["agno"] == AGNO_PIN, \
        f"agno {versions['agno']} is installed; this module is pinned to {AGNO_PIN}. Run: uv pip install -r requirements.txt"
    print(f"      Python {sys.version.split()[0]}, agno {versions['agno']}, anthropic {versions['anthropic']}")


@offline(0)
def settings_and_samples_ready():
    from job_hunt import cache, profile, settings
    assert settings.SEARCH_MODE in {"cached", "live"}, "SEARCH_MODE in .env must be cached or live"
    # One rule for USD_TO_PHP, with or without a .env: a missing or empty rate is a note, not a FAIL.
    # Every check uses its own rate (CHECK_RATE), and python hunt.py stops and asks for yours before
    # the Hunter runs, so nothing is paid for. Only a rate that is there but not a number fails.
    typed = os.getenv("USD_TO_PHP", "").strip()
    assert not typed or settings.USD_TO_PHP, \
        f"USD_TO_PHP={typed} in .env is not a number above 0. Paste the day's rate, for example USD_TO_PHP=56"
    assert settings.INDEX_JSON.exists(), "postings/index.json is missing. Get the repo's postings/ folder back"
    index = cache.load_index()
    assert len(index) == 10, f"postings/index.json should list the 10 sample posts; it lists {len(index)}"
    for post in index:
        assert (settings.POSTINGS_DIR / post["file"]).exists(), f"missing postings/{post['file']}"
    listed = {post["url"] for post in index}
    for c in posting_cases():
        assert c["url"] in listed, f"case {c['id']} points at a URL that is not in postings/index.json"
    for name in ("resume.md", "wants.json"):
        assert (SAMPLE_ME / name).exists(), f"me/sample/{name} is missing; the checks read the sample person from it"
    try:
        profile.load_resume(), profile.load_wants()  # your own files, as hunt.py will read them
    except profile.ProfileError as e:
        raise AssertionError(str(e))
    assert settings.CHAIN_MODE in {"cached", "live"}, "CHAIN_MODE in .env must be cached or live"
    for path in (settings.CHAIN_JSON, settings.EMPLOYERS_JSON, settings.CHAIN_CACHE):
        assert path.exists(), f"{path.relative_to(ROOT).as_posix()} is missing. Get it back from the repo"
    rate = f"USD_TO_PHP={settings.USD_TO_PHP:g}" if settings.USD_TO_PHP else "USD_TO_PHP not set yet"
    print(f"      setup ok, SEARCH_MODE={settings.SEARCH_MODE}, CHAIN_MODE={settings.CHAIN_MODE}, 10 sample posts, {rate}")
    if not settings.USD_TO_PHP:
        print(f"      that can wait: every check uses its own rate ({CHECK_RATE:g}). Before python hunt.py, "
              "paste the host's rate after USD_TO_PHP= in .env")


@offline(0)
def browser_ui_ready():
    try:
        import app  # the web page: python app.py
    except ImportError as e:
        raise AssertionError(f"app.py is missing or can't be imported ({e}). Get it back from the repo")
    page = getattr(app, "UI", ROOT / "ui" / "index.html")
    assert Path(page).exists(), "ui/index.html is missing. Get the repo's ui/ folder back"


@live(0)
def anthropic_key_works():
    assert (ROOT / ".env").exists(), \
        "No .env yet. Run: copy .env.example .env   then paste your Anthropic key into it (or run python check.py --offline)"
    from job_hunt import settings  # noqa: F401  (loads .env)
    key = os.getenv("ANTHROPIC_API_KEY", "")
    assert key and "your-key" not in key and key.startswith("sk-ant-"), \
        "ANTHROPIC_API_KEY in .env is empty or still the placeholder. Paste your key from console.anthropic.com " \
        "into .env, or run python check.py --offline"
    import anthropic
    try:
        anthropic.Anthropic().models.list(limit=1)  # free: lists models, no tokens
    except anthropic.AuthenticationError:
        raise AssertionError("Anthropic rejected the key in .env (401). Create a new key in the Claude Console.")
    except anthropic.APIConnectionError:
        raise AssertionError("Can't reach Anthropic. Check your internet connection, then run this again.")


# ================================================================ Phase 1: search

@offline(1)
def todo1_web_search_tool():
    from job_hunt import hunter
    tool = hunter.WEB_SEARCH
    if not tool:
        todo("TODO 1: write the WEB_SEARCH dict in job_hunt/hunter.py" + leftover("job_hunt/hunter.py", "WEB_SEARCH"))
    assert tool.get("type") == "web_search_20250305", 'type should be "web_search_20250305" (the basic version)'
    assert tool.get("name") == "web_search", 'name must be exactly "web_search"'
    assert tool.get("max_uses") == 5, '"max_uses": 5 caps what one hunt can cost'
    where = tool.get("user_location") or {}
    assert where.get("type") == "approximate", 'user_location needs "type": "approximate"'
    assert where.get("country") == "PH", 'user_location needs "country": "PH"'
    assert where.get("city") == "Manila" and where.get("timezone") == "Asia/Manila", \
        'user_location needs "city": "Manila" and "timezone": "Asia/Manila"'
    extra = set(tool) - {"type", "name", "max_uses", "user_location"}
    assert not extra, f"WEB_SEARCH has keys this session doesn't use: {', '.join(sorted(extra))}"


@offline(1)
def todo2_web_fetch_tool():
    from job_hunt import hunter
    tool = hunter.WEB_FETCH
    if not tool:
        todo("TODO 2: write the WEB_FETCH dict in job_hunt/hunter.py" + leftover("job_hunt/hunter.py", "WEB_FETCH"))
    assert tool.get("type") == "web_fetch_20250910", 'type should be "web_fetch_20250910" (the basic version)'
    assert tool.get("name") == "web_fetch", 'name must be exactly "web_fetch"'
    assert tool.get("max_uses") == 10, '"max_uses": 10 matches the 10 jobs the Hunter may save'
    assert tool.get("max_content_tokens") == 8000, '"max_content_tokens": 8000 keeps a long posting from flooding the context'
    extra = set(tool) - {"type", "name", "max_uses", "max_content_tokens"}
    assert not extra, f"WEB_FETCH has keys this session doesn't use: {', '.join(sorted(extra))}"


@offline(1)
def todo3_hunter_tools():
    from agno.agent import Agent
    from job_hunt import cache, hunter, tools
    with scratch("cached"):
        try:
            agent = hunter.build_hunter()
        except NotImplementedError:
            todo("TODO 3: give the Hunter its tools in build_hunter() (job_hunt/hunter.py)")
    assert agent is not None, returned_none(hunter.build_hunter)
    assert isinstance(agent, Agent), "build_hunter() should return an Agent"
    have = agent.tools or []
    if not any(t is cache.search_jobs for t in have) or not any(t is cache.read_posting for t in have):
        todo("TODO 3: give the Hunter its tools: tools=[*web, save_job]")
    assert not any(isinstance(t, dict) for t in have), \
        "cached mode should use cache.search_jobs and cache.read_posting, not the two server tools"
    assert any(t is tools.save_job for t in have), "add save_job to the list: tools=[*web, save_job]"
    assert agent.name == "Hunter" and agent.instructions is hunter.HUNT_RULES, "keep name=\"Hunter\" and instructions=HUNT_RULES"
    assert agent.model is not None and "claude" in agent.model.id, "use model=Claude(id=MODEL)"
    if not hunter.WEB_SEARCH or not hunter.WEB_FETCH:
        todo("the cached half is right; the live half needs TODOs 1 and 2 first")
    with scratch("live"):
        have = hunter.build_hunter().tools or []
    assert any(t is hunter.WEB_SEARCH for t in have) and any(t is hunter.WEB_FETCH for t in have), \
        'with SEARCH_MODE=live the Hunter should get [WEB_SEARCH, WEB_FETCH]'
    assert not any(t is cache.search_jobs or t is cache.read_posting for t in have), \
        "with SEARCH_MODE=live the cached tools should not be offered"
    assert any(t is tools.save_job for t in have), "live mode needs save_job too: tools=[*web, save_job]"


@offline(1)
def cached_tools_read_the_sample_posts():
    from job_hunt import cache, jobs
    with scratch():
        jobs.start_run()
        listing = cache._search_jobs("junior AI engineer remote Philippines")
        urls = re.findall(r"https://\S+", listing)
        assert listing.startswith("RESULTS") and len(urls) == 10, "search_jobs should list the 10 sample posts"
        assert jobs.page_read(urls[0]) is None, "a page nobody read should not count as read"
        page = cache._read_posting(urls[0])
        assert page.startswith("PAGE") and "Junior AI Engineer" in page, "read_posting should return the page text"
        assert jobs.page_read(urls[0] + "/"), "read_posting should remember the page, so save_job knows it was read"
        assert cache._read_posting("https://careers.bituin-labs.example.com/jobs/ceo").startswith("ERROR"), \
            "a URL that search_jobs never returned should give ERROR"
        assert cache._read_posting("index.json").startswith("ERROR"), "only pages listed in index.json can be read"
    for fn in (cache.search_jobs, cache.read_posting):
        assert fn.strict is True and fn.parameters.get("additionalProperties") is False


@live(1)
def hunter_reads_the_ten_cached_posts():
    import hunt
    from job_hunt import jobs, tools
    urls = {jobs.same_page(c["url"]) for c in posting_cases()}
    with scratch(), before_phase_3():
        out = hunt.hunt_jobs(say=quiet)
        saved_links = {jobs.same_page(link) for job in jobs.load() for link in job.links}
    assert out.status != "error", out.reply
    read = {jobs.same_page(url) for url in out.read}
    print(f"      searches: {len(out.searches)}, posts read: {len(read & urls)} of 10, "
          f"save_job calls: {out.tools_called.count('save_job')}")
    assert out.searches, "the Hunter never searched. Is TODO 3 done in job_hunt/hunter.py?"
    assert urls <= read, f"the Hunter read {len(read & urls)} of the 10 sample posts; it should read every one"
    if tools.save_job is None:
        print("      save_job is Phase 2 (TODO 4), so nothing is saved yet")
        return
    assert saved_links <= urls, "a saved URL is not one of the sample posts: " + ", ".join(sorted(saved_links - urls))
    assert out.saved == 10, f"{out.saved} of the 10 sample posts were saved; the Hunter should save every post it read"


@live(1)
def one_real_web_search():
    from agno.agent import Agent
    from agno.models.anthropic import Claude
    from job_hunt import hunter, settings
    smoke = Agent(name="Smoke test", model=Claude(id=settings.MODEL), tools=[{**hunter.WEB_SEARCH, "max_uses": 1}],
                  instructions=["Search the web once, then answer in two lines and name the page you used."])
    run = smoke.run("Find one current junior AI engineer job that is open to people in the Philippines.")
    error = hunter.run_error(run)
    assert "not enabled" not in error.lower(), \
        "Web search is switched off for your Claude Console org. Ask the org admin to turn it on; until then, stay in cached mode."
    assert not error, f"the call to Claude failed: {error[:200]}"
    asked, results, cited = hunter.searches(run), hunter.search_results(run), hunter.cited_urls(run)
    print(f"      searched: {asked[0] if asked else '-'}")
    print(f"      {len(results)} results, {len(cited)} cited" + (f", e.g. {cited[0]}" if cited else ""))
    assert asked, "Claude answered without searching. Run it again"
    assert results, "the search came back with no results (an error result or the search limit). Run it again"
    assert cited, "no result was cited in the reply. Run it again"


# ================================================================ Phase 2: ground and score

SAVE_JOB_PROPS = ["url", "title", "company", "setup", "open_to_ph", "shift", "pay_listed", "pay_min", "pay_max",
                  "pay_currency", "pay_period", "skills", "years_required", "still_open", "red_flags", "evidence"]
ENUMS = {"setup": ["Remote", "Hybrid", "Onsite", "Unclear"], "open_to_ph": ["Yes", "No", "Unclear"],
         "shift": ["Day", "Night", "Flexible", "Unclear"], "pay_currency": ["PHP", "USD", "Other", "None"],
         "pay_period": ["hour", "month", "year", "None"]}
KINDS = {"url": "string", "title": "string", "company": "string", "pay_listed": "boolean", "pay_min": "number",
         "pay_max": "number", "skills": "array", "years_required": "number", "still_open": "boolean",
         "red_flags": "array", "evidence": "object"}


@offline(2)
def todo4_save_job_strict():
    from agno.tools.function import Function
    from job_hunt import tools
    from job_hunt.jobs import GROUNDED_FIELDS
    if not tools.SAVE_JOB_SCHEMA or tools.save_job is None:
        todo("TODO 4: write SAVE_JOB_SCHEMA and the save_job Function in job_hunt/tools.py"
             + leftover("job_hunt/tools.py", "SAVE_JOB_SCHEMA", "save_job"))
    schema = tools.SAVE_JOB_SCHEMA
    if "evidence" not in schema.get("properties", {}):
        todo('TODO 4: add the nested "evidence" object to SAVE_JOB_SCHEMA, and "evidence" to required')
    problem = strict_schema_problems(schema, SAVE_JOB_PROPS)
    assert not problem, f"SAVE_JOB_SCHEMA: {problem}"
    props = schema["properties"]
    for name, kind in KINDS.items():
        assert props[name].get("type") == kind, f'{name} should be "type": "{kind}"'
    for name, choices in ENUMS.items():
        assert props[name].get("type") == "string" and props[name].get("enum") == choices, \
            f"{name} should be a string with enum {choices}"
    for name in ("skills", "red_flags"):
        assert props[name].get("items") == {"type": "string"}, f'{name} should have "items": {{"type": "string"}}'
    problem = strict_schema_problems(props["evidence"], list(GROUNDED_FIELDS))
    assert not problem, f"evidence: {problem} (a nested object follows the same strict rules)"
    for name in GROUNDED_FIELDS:
        assert props["evidence"]["properties"][name].get("type") == "string", f"evidence.{name} should be a string"
    assert isinstance(tools.save_job, Function), "save_job should be a Function(...)"
    assert tools.save_job.name == "save_job", 'name="save_job"'
    assert tools.save_job.strict is True, "add strict=True"
    assert tools.save_job.parameters == schema, "parameters=SAVE_JOB_SCHEMA"
    assert getattr(tools.save_job.entrypoint, "__name__", "") == "_save_job", "entrypoint=_save_job"


@offline(2)
def save_job_locks_live_in_code():
    from job_hunt import cache, jobs, tools
    one, two, four, six, nine = (case(n)["saved"] for n in (1, 2, 4, 6, 9))
    with scratch():
        # read before save
        jobs.start_run()
        assert tools._save_job(**one).startswith("REFUSED: not read this run"), "a job that was never read must be refused"
        cache._read_posting(one["url"])
        assert tools._save_job(**one).startswith("SAVED"), "a job that was read should save"
        assert tools._save_job(**one).startswith("DUPLICATE"), "the same URL twice is saved once"
        # no duplicates: the repost merges into the employer's own page, and both links are kept
        cache._read_posting(nine["url"])
        assert tools._save_job(**nine).startswith("DUPLICATE"), "same company and title on another link is a duplicate"
        merged = jobs.load()
        assert len(merged) == 1 and merged[0].links == [one["url"], nine["url"]], "one job should keep both links"
        assert merged[0].pay_max == 100000 and "repost" in " ".join(merged[0].notes), \
            "the employer's own page is the one shown; the repost's different pay goes in notes"
        assert jobs.saves_this_run() == 2
        # ... whichever was saved first
        jobs.start_run()
        for saved in (nine, one):
            cache._read_posting(saved["url"])
            tools._save_job(**saved)
        again = jobs.load()
        assert len(again) == 1 and again[0].url == one["url"] and again[0].links == merged[0].links, \
            "saving the repost first should give the same job"
        assert again[0].notes == merged[0].notes
        # ... and a board's setup tag on the title doesn't make it another job (a real hunt found one so)
        assert jobs.title_key("AI/ML Engineer | REMOTE") == jobs.title_key("AI/ML Engineer") \
            == jobs.title_key("AI/ML Engineer (Remote)") == jobs.title_key("AI/ML Engineer - Hybrid"), \
            "a trailing (Remote), | REMOTE or - Hybrid must not split one job in two"
        assert jobs.title_key("Remote Operations Lead") == "remote operations lead", "only a TRAILING tag is dropped"
        # no guessed pay
        jobs.start_run()
        cache._read_posting(six["url"])
        tools._save_job(**{**six, "pay_min": 50000, "pay_max": 70000, "pay_currency": "PHP", "pay_period": "month"})
        guessed = jobs.load()[0]
        assert (guessed.pay_min, guessed.pay_max, guessed.pay_currency, guessed.pay_period) == (0, 0, "None", "None"), \
            "pay_listed false: the pay fields are zeroed, whatever was sent"
        jobs.start_run()
        cache._read_posting(six["url"])
        assert tools._save_job(**{**six, "pay_currency": None, "pay_period": None}).startswith("SAVED"), \
            'Agno hands the text "None" to a tool as None; save_job should read it as "None"'
        assert jobs.load()[0].pay_currency == "None"
        # evidence: a quote that is not on the page backs up nothing
        cache._read_posting(two["url"])
        reply = tools._save_job(**{**two, "shift": "Day", "evidence": {**two["evidence"], "shift": "Day shift, Manila time"}})
        misquoted = jobs.load()[1]
        assert "shift" in reply and misquoted.shift == "Unclear" and misquoted.downgraded == ["shift"], \
            "a field whose quote is not on the page becomes Unclear"
        assert misquoted.setup == "Remote" and misquoted.pay_max == 75000, "fields with a real quote keep their value"
        # ... and the pay numbers must be in the pay quote
        cache._read_posting(four["url"])
        tools._save_job(**{**four, "pay_min": 250000, "pay_max": 250000})
        misread = jobs.load()[2]
        assert not misread.pay_listed and misread.pay_max == 0 and misread.downgraded == ["pay"], \
            "PHP 25,000 saved as 250,000 must not stand: the number is not in its own quote"
        # ... read the way job posts write them: "40-60k" is 40,000 to 60,000 (a real post wrote it so)
        assert tools._amounts("PHP 40-60k/month") == {40000, 60000}, "in '40-60k' the k belongs to both ends"
        assert tools._amounts("₱80,000 to ₱100,000") == {80000, 100000} and tools._amounts("80k") == {80000}
        # a cap of 10
        jobs.start_run()
        for c in posting_cases():
            cache._read_posting(c["url"])
            tools._save_job(**c["saved"])
        assert jobs.saves_this_run() == 10 and len(jobs.load()) == 9
        extra = tools._save_job(**{**two, "title": "One job too many"})
        assert extra.startswith("REFUSED") and "10" in extra, "the 11th save of a run must be refused"
        assert len(jobs.load()) == 9


@offline(2)
def pay_math_is_code():
    from job_hunt import jobs, settings
    with scratch():
        assert jobs.monthly_php(job_of(1)) == 100000, "PHP a month: the top of the range, as it is"
        assert jobs.monthly_php(job_of(5)) == 44800, "USD 5 an hour x 160 hours x 56"
        assert jobs.monthly_php(job_of(5), 5) == 44800
        assert jobs.monthly_php(job_of(3)) == 504000, "USD 9,000 a month x 56"
        assert jobs.monthly_php(job_of(1, pay_min=960000, pay_max=1200000, pay_period="year")) == 100000, "yearly / 12"
        assert jobs.monthly_php(job_of(6)) == 0, "pay not listed is 0, never a guess"
        assert jobs.monthly_php(job_of(1, pay_currency="Other")) == 0, "a currency code can't convert gives 0"
        assert jobs.pay_text(job_of(1)) == "PHP 80,000-100,000/mo" and jobs.pay_text(job_of(8)) == "PHP 65,000/mo"
        assert jobs.pay_text(job_of(6)) == "pay not listed (check this)"
        settings.USD_TO_PHP = None
        try:
            jobs.monthly_php(job_of(5))
            raise AssertionError("dollar pay with no USD_TO_PHP should stop with a clear message")
        except jobs.RateError as e:
            assert "USD_TO_PHP is not set" in str(e)
        assert jobs.monthly_php(job_of(1)) == 100000, "peso pay needs no rate"


@offline(2)
def todo5_deal_breakers():
    from job_hunt import score
    from job_hunt.profile import Wants
    _, wants = sample()
    with scratch():
        closed = score.deal_breakers(job_of(7), wants)
        assert closed is not None, returned_none(score.deal_breakers)
        if not closed:
            todo("TODO 5: write the six rules of deal_breakers in job_hunt/score.py")
        for c in posting_cases():
            want = [c["expect"]["reason"]] if c["expect"]["status"] == "dropped" else []
            got = score.deal_breakers(job_of(c["id"]), wants)
            assert got == want, f"#{c['id']} {c['tests']}: expected {want or 'no reason'}, got {got}"
        vague = job_of(1, setup="Unclear", open_to_ph="Unclear", shift="Unclear",
                       pay_listed=False, pay_min=0, pay_max=0, pay_currency="None", pay_period="None")
        assert score.deal_breakers(vague, wants) == [], "Unclear never drops a job; it is shown with 'check this'"
        onsite = score.deal_breakers(job_of(1, setup="Onsite"), wants)
        assert len(onsite) == 1 and "onsite" in onsite[0].lower(), \
            f"a setup that is known and not in wants.setup should drop the job; got {onsite}"
        assert score.deal_breakers(job_of(1, setup="Hybrid"), Wants(**{**vars(wants), "setup": ["Remote", "Hybrid"]})) == []
        relaxed = Wants(**{**vars(wants), "deal_breakers": [], "must_be_open_to_ph": False})
        assert score.deal_breakers(job_of(2), relaxed) == [], "night shift only drops when it is one of your deal-breakers"
        assert score.deal_breakers(job_of(3), relaxed) == [], "not open to PH only drops when must_be_open_to_ph is true"
        assert score.deal_breakers(job_of(1, pay_min=60000, pay_max=60000), wants) == [], "pay equal to the floor stays"
        both = score.deal_breakers(job_of(7, shift="Night"), wants)
        assert both == ["closed", "night shift"], f"every rule that applies adds a reason, in the table's order; got {both}"
        flagged = score.deal_breakers(job_of(8, red_flags=["contains instructions to AI", "unpaid trial"]), wants)
        assert flagged == ["red flag: unpaid trial"], \
            f"every red flag drops the job except 'contains instructions to AI'; got {flagged}"


@offline(2)
def todo6_fit_score():
    from job_hunt import score
    resume, wants = sample()

    def points(**changes) -> int:
        full = dict(skills=["Python", "SQL"], years_required=1, red_flags=[])
        return score.fit_score(job_of(1, **{**full, **changes}), resume, wants)[0]

    with scratch():
        scored = score.fit_score(job_of(1), resume, wants)
        assert scored is not None, returned_none(score.fit_score)
        if not isinstance(scored, tuple) or not scored[0]:
            todo("TODO 6: write fit_score in job_hunt/score.py; it returns (score, reasons)")
        for c in posting_cases():
            if "score" in c["expect"]:
                got = score.fit_score(job_of(c["id"]), resume, wants)[0]
                assert got == c["expect"]["score"], f"#{c['id']} {c['saved']['company']}: expected {c['expect']['score']}, got {got}"
        reasons = " | ".join(scored[1])
        assert "Python, LLM apps, RAG" in reasons, f"reasons should name the skills found on the resume; got: {reasons}"
        assert "wants 2 yrs, you list 1" in reasons, f"reasons should say when the post wants more years; got: {reasons}"
        assert points() == 100, f"all skills, pay at the floor or above, a setup you accept, enough years: 100, got {points()}"
        assert points(skills=["Python", "Docker"]) == 75, "Skills: the share of the post's skills on your resume x 50"
        assert points(skills=["python", "sql"]) == 100, "skills match whatever the capital letters"
        assert points(pay_listed=False, pay_min=0, pay_max=0, pay_currency="None", pay_period="None") == 90, \
            "Pay: 10 when pay isn't listed"
        assert points(pay_min=10, pay_max=12, pay_currency="USD", pay_period="hour") == 100, \
            "Pay: compare jobs.monthly_php(job) with the floor, so dollars and hourly pay work too"
        assert points(setup="Unclear") == 92, "Setup: 7 when Unclear"
        assert points(years_required=2) == 92, "Experience: 7 when the post wants one year more than you list"
        assert points(years_required=3) == 85, "Experience: 0 when it wants two or more years above yours"
        try:
            assert points(skills=[]) == 50, "a post that lists no skills earns no skill points"
        except ZeroDivisionError:
            raise AssertionError("a post that lists no skills divides by zero: give it 0 skill points")


@offline(2)
def deal_breakers_agree_with_the_proof_rule():
    """score.keep_bit is the rule a Proof of Fit proves. It must agree with deal_breakers on every fact."""
    from job_hunt import jobs, score
    from job_hunt.profile import Wants
    _, wants = sample()
    with scratch():
        if not score.deal_breakers(job_of(7), wants):
            todo("this check needs TODO 5 (deal_breakers in score.py) first")
        assert score.profile_vector(wants) == [1, 1, 0, 0, 1, 60000]
        count = 0
        accepted = (["Remote"], ["Hybrid"], ["Onsite"], ["Remote", "Hybrid"], ["Remote", "Hybrid", "Onsite"])
        for must, setups, night in product((True, False), accepted, (True, False)):
            person = Wants(**{**vars(wants), "must_be_open_to_ph": must, "setup": setups,
                              "deal_breakers": ["night shift"] if night else ["training fee"]})
            profile = score.profile_vector(person)
            for still_open, ph, setup, shift, pay in product((True, False), jobs.OPEN_TO_PH, jobs.SETUPS, jobs.SHIFTS,
                                                             (None, 59999, 60000, 60001)):
                job = job_of(1, still_open=still_open, open_to_ph=ph, setup=setup, shift=shift, pay_listed=pay is not None,
                             pay_min=pay or 0, pay_max=pay or 0, pay_currency="PHP" if pay else "None",
                             pay_period="month" if pay else "None", red_flags=[])
                facts = jobs.facts(job)
                by_rules, by_proof = not score.deal_breakers(job, person), score.keep_bit(facts, profile)
                assert by_rules == by_proof, \
                    f"facts {facts} against profile {profile}: deal_breakers says {'keep' if by_rules else 'drop'}, " \
                    f"keep_bit says {'keep' if by_proof else 'drop'}"
                count += 1
        dollars = job_of(5)  # hourly dollars, converted by code before the rule sees them
        assert score.keep_bit(jobs.facts(dollars), score.profile_vector(wants)) is False
    print(f"      {count:,} combinations of facts and wants agree")


@offline(2)
def job_facts_ids_and_downgrade():
    """What Phase 3 builds on: the six facts in order, the ids, norm() and downgrade()."""
    from job_hunt import jobs
    with scratch():
        assert jobs.FACT_FIELDS == ("still_open", "open_to_ph", "setup", "shift", "pay_listed", "pay_top_php_month")
        assert jobs.GROUNDED_FIELDS == ("title", "setup", "open_to_ph", "shift", "pay", "status")
        want = {1: [1, 1, 0, 0, 1, 100000], 3: [1, 0, 0, 2, 1, 504000], 5: [1, 1, 0, 2, 1, 44800],
                6: [1, 1, 0, 0, 0, 0], 7: [0, 1, 0, 0, 1, 85000], 8: [1, 2, 0, 3, 1, 65000]}
        for n, facts in want.items():
            assert jobs.facts(job_of(n)) == facts, f"facts of case {n}: expected {facts}, got {jobs.facts(job_of(n))}"
        assert jobs.facts(job_of(2, setup="Hybrid"))[2:4] == [1, 1] and jobs.facts(job_of(1, setup="Onsite"))[2] == 2
    job = job_of(1)
    assert job.id == "bituin-labs-junior-ai-engineer"
    assert job.posting_id == "0x" + hashlib.sha256(job.url.encode()).hexdigest()
    assert job.title_hash == "0x" + hashlib.sha256(b"junior ai engineer").hexdigest()
    for spelling in ("PHP 80,000 – 100,000 per month", "₱80,000 - 100,000  per month", "P80,000 — 100,000 per month",
                     "php80,000 - 100,000 PER MONTH"):
        assert jobs.norm(spelling) == "php 80,000 - 100,000 per month", f"norm({spelling!r}) gave {jobs.norm(spelling)!r}"
    assert jobs.norm("We’re  “remote”") == "we're \"remote\""
    for name in ("setup", "open_to_ph", "shift", "title"):
        job.downgrade(name)
        assert getattr(job, name) == "Unclear"
    job.downgrade("pay")
    assert (job.pay_listed, job.pay_min, job.pay_max, job.pay_currency, job.pay_period) == (False, 0, 0, "None", "None")
    closed = job_of(7)
    closed.downgrade("status")
    assert closed.still_open is True and closed.downgraded == ["status"]
    assert job.downgraded == ["setup", "open_to_ph", "shift", "title", "pay"] and job.id == "bituin-labs-junior-ai-engineer"
    try:
        job.downgrade("company")
        raise AssertionError("downgrade() should refuse a field that is not in GROUNDED_FIELDS")
    except ValueError:
        pass
    again = jobs.Job.from_dict(json.loads(json.dumps(job.to_dict())))
    assert again == job, "a Job should survive a round trip through jobs.json"


@offline(2)
def scripted_hunt_gives_the_expected_shortlist():
    """The whole pipeline with a scripted Hunter in Claude's place: real tools, real locks, real scoring."""
    from agno.agent import Agent
    import hunt
    from job_hunt import settings
    need_hunter_tools(), need_save_job(), need_scoring()
    for reverse in (False, True):  # the posts in order, then backwards: the repost before the employer's page
        said = []
        with scratch(), before_phase_3(), mock.patch.object(Agent, "run", scripted_hunter(reverse)):
            out = hunt.hunt_jobs(say=said.append)
            reloaded = hunt.load_shortlist()
        assert out.status == "ok", f"the hunt stopped: {out.reply}"
        assert (out.saved, out.merged) == (10, 1), f"expected 10 saved and 1 duplicate merged; got {out.saved} and {out.merged}"
        assert (len(out.shortlist), len(out.dropped)) == (3, 6), \
            f"expected 3 kept and 6 dropped; got {len(out.shortlist)} and {len(out.dropped)}"
        problems = [f"#{c['id']} {c['tests']}: {p}" for c in posting_cases() if (p := judge(c, out, exact=True))]
        assert not problems, "; ".join(problems)
        assert [m.job.company for m in out.shortlist] == ["Bituin Labs", "Daloy Health", "Alon Digital"]
        assert any("repost" in note for note in out.shortlist[0].job.notes), "the repost's different pay should be noted"
        assert all(m.badge == "NO PROOF" and not m.proven for m in out.shortlist), "nothing is proven before step 4 runs"
        assert [m.job.id for m in reloaded] == [m.job.id for m in out.shortlist], "the shortlist should be saved for --tailor N"
        text = "\n".join(said + hunt.shortlist_lines(out))
        for part in ("1. Hunter searches and reads job posts (cached)", "read_posting x 10, save_job x 10",
                     "2. Gate: 10 saved, 1 duplicate merged, 9 to score", "3. Score (code): 3 kept, 6 dropped",
                     "Top matches for: Junior AI Engineer | Remote, PH OK | PHP 60,000+/mo | no night shift",
                     "PHP 80,000-100,000/mo", "pay not listed (check this)", "tried to give the agent instructions",
                     "Dropped 6:", "USD pay below floor (1)"):
            assert part in text, f"the printed run is missing: {part}"
    no_key = SimpleNamespace(status="ERROR", content="Could not resolve authentication method.", tools=None, messages=None)
    with scratch(), before_phase_3(), mock.patch.object(Agent, "run", return_value=no_key):
        failed = hunt.hunt_jobs(say=quiet)
    assert failed.status == "error" and "ANTHROPIC_API_KEY" in failed.reply, "a failed call to Claude should say what to fix"
    with scratch(), mock.patch.object(Agent, "run") as run:
        settings.USD_TO_PHP = None
        no_rate = hunt.hunt_jobs(say=quiet)
    assert no_rate.status == "error" and "USD_TO_PHP is not set" in no_rate.reply and not run.called, \
        "with no USD_TO_PHP the hunt should stop before the Hunter runs, so nothing is paid for and thrown away"
    print(f"      10 saved, 1 merged, 3 kept: " + ", ".join(f"{m.score} {m.job.company}" for m in out.shortlist))


def fake_live_run(agent, message=None, **kwargs):
    """A live run as Agno returns it: your tool calls in run.tools, the server tool blocks on the assistant message."""
    from agno.tools.function import Function
    one, two, four = (case(n) for n in (1, 2, 4))
    save = next(t.entrypoint for t in agent.tools if isinstance(t, Function) and t.name == "save_job")
    wrong_shift = {**two["saved"], "shift": "Day", "evidence": {**two["saved"]["evidence"], "shift": "Day shift, Manila time"}}
    calls = [SimpleNamespace(tool_name="save_job", tool_args=args, result=save(**args))
             for args in (one["saved"], wrong_shift, four["saved"])]  # case 4 is saved without being fetched

    def fetch(n: int, url: str, content: dict) -> list[dict]:
        return [{"type": "server_tool_use", "id": f"srvtoolu_{n}", "name": "web_fetch", "input": {"url": url}},
                {"type": "web_fetch_tool_result", "tool_use_id": f"srvtoolu_{n}", "content": content}]

    def page(c: dict) -> dict:
        return {"type": "web_fetch_result", "url": c["url"], "retrieved_at": "2026-12-03T06:02:11Z",
                "content": {"type": "document", "title": c["saved"]["title"],
                            "source": {"type": "text", "media_type": "text/plain", "data": page_of(c["id"])}}}

    blocks = [
        {"type": "server_tool_use", "id": "srvtoolu_0", "name": "web_search", "input": {"query": "junior AI engineer Philippines remote"}},
        {"type": "web_search_tool_result", "tool_use_id": "srvtoolu_0",
         "content": [{"type": "web_search_result", "url": one["url"], "title": "Junior AI Engineer", "encrypted_content": "x"}]},
        *fetch(1, one["url"], page(one)), *fetch(2, two["url"], page(two)),
        *fetch(3, "https://jobs.example.com/app", {"type": "web_fetch_tool_result_error", "error_code": "url_not_accessible"}),
    ]
    cited = SimpleNamespace(raw=[{"type": "web_search_result_location", "url": one["url"], "title": "Junior AI Engineer",
                                  "cited_text": "Junior AI Engineer", "encrypted_index": "x"}], urls=[])
    message = SimpleNamespace(role="assistant", provider_data={"server_tool_blocks": blocks}, citations=cited)
    return SimpleNamespace(content="Saved 3 jobs.", tools=calls, messages=[message], citations=cited)


@offline(2)
def live_hunt_is_locked_after_the_run():
    """Server tools run at Anthropic, so read-before-save and the evidence lock check a live hunt when it ends."""
    from agno.agent import Agent
    import hunt
    from job_hunt import hunter
    need_hunter_tools(), need_save_job(), need_scoring()
    if not hunter.WEB_SEARCH or not hunter.WEB_FETCH:
        todo("this check needs TODOs 1 and 2 (WEB_SEARCH and WEB_FETCH in hunter.py) first")
    said = []
    with scratch("live"), before_phase_3(), mock.patch.object(Agent, "run", fake_live_run):
        out = hunt.hunt_jobs(say=said.append)
    assert out.status == "ok", f"the hunt stopped: {out.reply}"
    assert out.searches == ["junior AI engineer Philippines remote"] and len(out.read) == 2
    assert out.skipped == [("https://jobs.example.com/app", "url_not_accessible")], "a failed fetch should be named, not hidden"
    assert out.saved == 3 and out.unread == [case(4)["url"]], "a saved job with no web_fetch result must be dropped"
    kept = {m.job.company: m.job for m in out.shortlist}
    assert set(kept) == {"Bituin Labs", "Sinag Support Co."} and not out.dropped
    assert kept["Sinag Support Co."].shift == "Unclear", "a quote that is not on the fetched page marks its field Unclear"
    assert kept["Bituin Labs"].downgraded == [], "quotes that are on the fetched page keep their fields"
    text = "\n".join(said)
    for part in ('web_search("junior AI engineer Philippines remote")', "web_fetch x 2, save_job x 3",
                 "skipped https://jobs.example.com/app: url_not_accessible", "dropped, never read"):
        assert part in text, f"the printed run is missing: {part}"


@live(2)
def hunter_then_code_gives_the_shortlist():
    import hunt
    with scratch(), before_phase_3():
        out = hunt.hunt_jobs(say=quiet)
    assert out.status == "ok", f"the hunt stopped: {out.reply}"
    for line in hunt.shortlist_lines(out):
        print(f"      {line}")
    assert (out.saved, out.merged) == (10, 1), f"expected 10 saved and 1 duplicate merged; got {out.saved} and {out.merged}"
    problems = [f"#{c['id']} {c['tests']}: {p}" for c in posting_cases() if (p := judge(c, out))]
    assert not problems, "; ".join(problems)


# ================================================================ Phase 3: prove, and the finished Tailor

@offline(3)
def honesty_gate_catches_three_bad_drafts():
    from job_hunt import honesty
    from job_hunt.tailor import Bullet
    resume, _ = sample()
    good = honesty.check(tailored_draft(), resume)
    assert good.ok and good.rule == 0, f"a draft built from real resume lines should pass; rule {good.rule}: {good.reason}"
    assert good.reason == "6 of 6 bullets trace to a line in resume.md"
    invented = honesty.check(with_bullet("Led a team of engineers at a bank", "Led a team of engineers at a bank"), resume)
    assert not invented.ok and invented.rule == 2, f"an invented resume line should stop at rule 2, not {invented.rule}"
    inflated = honesty.check(with_bullet(*INFLATED), resume)
    assert not inflated.ok and inflated.rule == 3, f"4 hours turned into 6 hours should stop at rule 3, not {inflated.rule}"
    borrowed = honesty.check(tailored_draft(skills_to_highlight=["Python", "Docker"]), resume)
    assert not borrowed.ok and borrowed.rule == 4, f"a skill borrowed from the posting should stop at rule 4, not {borrowed.rule}"
    assert honesty.check(None, resume).rule == 1 and honesty.check("Sorry, I can't.", resume).rule == 1
    assert honesty.check(tailored_draft(bullets=tailored_draft().bullets[:3]), resume).rule == 1, "3 bullets is not 4 to 6"
    claimed = honesty.check(with_bullet("Cut a weekly report from 4 hours to 30 minutes with Python and Docker",
                                        "Cut a team's weekly report time from 4 hours to 30 minutes with a Python script"), resume)
    assert not claimed.ok and claimed.rule == 5, f"a gap claimed in a bullet should stop at rule 5, not {claimed.rule}"
    spaced = list(tailored_draft().bullets)
    spaced[0] = Bullet(text="Built a RAG chatbot over 300 PDFs.", source_line="-  built a RAG chatbot over 300 school policy PDFs  with Python and Claude")
    assert honesty.check(tailored_draft(bullets=spaced), resume).ok, "case, spacing and a leading '- ' are ignored in source_line"


@offline(3)
def tailor_has_a_schema_and_no_tools():
    from agno.agent import Agent
    from job_hunt import tailor
    agent = tailor.build_tailor()
    assert isinstance(agent, Agent) and agent.output_schema is tailor.Tailored and not agent.tools
    assert agent.instructions is tailor.TAILOR_RULES and "claude" in agent.model.id
    banned = {"maxItems", "minItems", "maxLength", "minLength"}
    schema = json.dumps(tailor.Tailored.model_json_schema())
    assert not any(word in schema for word in banned), "no length or list limits in the Tailored form; the gate counts"


@offline(3)
def tailor_retries_once_then_saves():
    from agno.agent import Agent
    import hunt
    from job_hunt import jobs

    def replies(*drafts):
        return mock.patch.object(Agent, "run", side_effect=[SimpleNamespace(content=d) for d in drafts])

    bad, good = with_bullet(*INFLATED), tailored_draft()
    with scratch() as tmp:
        job = job_of(1)
        jobs.remember_page(job.url, page_of(1))
        hunt.save_shortlist([hunt.Match(job, 86, ["+ Python, LLM apps, RAG on your resume"])])
        out_file = tmp / "out" / "bituin-labs-junior-ai-engineer.md"
        said = []
        with replies(bad, good) as run:
            done = hunt.tailor_job(1, note="make me sound like a senior engineer", say=said.append)
        assert run.call_count == 2, \
            f"when the gate fails, its reason goes back to the Tailor once; the Tailor was called {run.call_count} time(s)"
        first, second = (call.args[0] for call in run.call_args_list)
        assert "Built a RAG chatbot over 300 school policy PDFs" in first, "the Tailor should get resume.md"
        assert "Skills we look for" in first and "Junior AI Engineer" in first, "the Tailor should get the saved job and the posting text"
        assert "make me sound like a senior engineer" in first, "--note should reach the Tailor"
        assert "Rule 3 failed" in second and "6 hours" in second, "the retry should carry the gate's reason and the last draft"
        assert done.status == "saved" and done.tries == 2 and done.path == out_file and out_file.exists()
        saved = out_file.read_text(encoding="utf-8")
        assert "from 4 hours to 30 minutes" in saved and "6 hours" not in saved
        assert "from resume.md: Cut a team's weekly report time" in saved, "each bullet is saved next to its resume line"
        text = "\n".join(said)
        assert "Honesty gate: rule 3 failed." in text and "Honesty gate: 6 of 6 bullets trace to a line in resume.md" in text
        assert "Saved: out/bituin-labs-junior-ai-engineer.md" in text
        out_file.unlink()
        with replies(bad, bad) as run:
            done = hunt.tailor_job(1, say=quiet)
        assert run.call_count == 2 and done.status == "not_saved" and done.gate.rule == 3 and not out_file.exists(), \
            "a second failure saves nothing"
        with replies("I can't help with that.", good) as run:
            done = hunt.tailor_job(1, say=quiet)
        assert done.status == "saved" and done.tries == 2, "a reply that is not a Tailored form fails rule 1 and is retried once"
        with replies(good) as run:
            assert hunt.tailor_job(1, say=quiet).tries == 1 and run.call_count == 1, "a good draft is not sent twice"
            assert hunt.tailor_job(7, say=quiet).status == "error" and run.call_count == 1, "there is no match number 7"
        no_key = SimpleNamespace(status="ERROR", content="Could not resolve authentication method.")
        with mock.patch.object(Agent, "run", side_effect=[no_key]) as run:
            done = hunt.tailor_job(1, say=quiet)
        assert done.status == "error" and "ANTHROPIC_API_KEY" in done.reply and run.call_count == 1, \
            "a failed call to Claude is reported as it is, not sent to the gate as a bad draft"


@offline(3)
def cases_file_is_complete():
    from job_hunt.jobs import norm
    cases = all_cases()
    assert [c["id"] for c in cases] == list(range(1, 13)), "cases.json should hold cases 1 to 12, in order"
    for c in cases:
        assert c.get("tests") and "expect" in c, f"case {c['id']} needs tests and expect"
    for c in posting_cases():
        assert c["expect"]["status"] in {"kept", "dropped", "merged"}, f"case {c['id']}: unknown status"
        assert set(c["saved"]) == set(SAVE_JOB_PROPS), f"case {c['id']}: saved should have every save_job field"
        page = norm(page_of(c["id"]))
        for name, quote in c["saved"]["evidence"].items():
            assert norm(quote) in page, \
                f"case {c['id']}: the {name} quote is not on its page. Run: python scripts/make_postings.py"
    assert len(posting_cases()) == 10 and {c["id"] for c in cases if "file" not in c} == {11, 12}
    forged, misread = case(11), case(12)
    assert forged.get("proof_of") == 1 and forged["expect"].get("badge") == "REJECTED", \
        "case 11 should edit the proof of case 1 and expect REJECTED"
    assert misread.get("copy_of") == 8 and "tamper" in misread and misread["expect"].get("badge") == "PARTLY PROVEN", \
        "case 12 should tamper with a copy of case 8's saved job and expect PARTLY PROVEN"


# ---------------------------------------------------------------- Phase 3: the proof checks

HOST_FIX = "Get the repo's proofs/ and chain_cache/ folders back (host: python prover/record_chain.py)"


@offline(3)
def recorded_answers_cover_the_sample_proofs():
    from job_hunt import chain, jobs, proof
    with scratch():
        cache = recorded_answers()
        assert cache.get("route") in {"override", "deployed"} and cache.get("recorded_at"), \
            f"chain_cache/glassnet.json does not say when and how it was recorded. {HOST_FIX}"
        assert chain.pinned_commitment().startswith("0x"), "chain.json should pin the profile commitment"
        for n in PROVEN_FIELDS:  # the three jobs the sample person keeps
            job = job_of(n)
            found = proof.load(job)
            assert found is not None, f"proofs/{job.id}.json is missing. {HOST_FIX}"
            assert not found.damaged, f"proofs/{job.id}.json: {found.damaged}"
            assert found.facts == jobs.facts(job), \
                f"proofs/{job.id}.json proves the facts {found.facts}, but the posting's are {jobs.facts(job)}. {HOST_FIX}"
            assert found.keep == 1 and found.profile_commitment == chain.pinned_commitment(), \
                f"proofs/{job.id}.json is not a proof of fit for the profile pinned in chain.json. {HOST_FIX}"
            assert chain.accepts(found.calldata).accepted, f"no recorded 'accepted' for proofs/{job.id}.json. {HOST_FIX}"
            own = proof.addresses_for(job.company)
            assert own, f"employers.json should list an address for {job.company}"
            record = chain.registered(own[0], job.posting_id).record
            assert record is not None and record.facts == found.facts and record.title_hash == job.title_hash, \
                f"no recorded registry answer says {job.company} registered this posting with these facts. {HOST_FIX}"
        edited = flip_byte(proof_data(job_of(1).id)["calldata"])
        assert chain.accepts(edited).rejected, f"Glassnet's rejection of the edited sample proof is not recorded. {HOST_FIX}"
        staged = json.loads(stage_edit((ROOT / "proofs" / f"{job_of(1).id}.json").read_text(encoding="utf-8")))
        assert chain.accepts(staged["calldata"]).rejected, f"Glassnet's rejection of the stage edit is not recorded. {HOST_FIX}"
    how = "the deployed contracts" if cache["route"] == "deployed" else "an eth_call override (contracts not deployed yet)"
    print(f"      recorded {cache['recorded_at']} through {how}: {len(cache['verifier_answers'])} verifier answers, "
          f"{len(cache['registry_answers'])} registry answers, {len(cache.get('log_answers') or {})} log answers")


@offline(3)
def strict_decoder_refuses_a_decoy():
    """What a proof says is read from its own bytes, and only when they are laid out exactly as the prover writes them."""
    from job_hunt import chain, jobs, proof
    job = job_of(1)
    file = proof_data(job.id)
    good = file["calldata"]
    with scratch():
        public = chain.decode(good)
        assert public.facts == jobs.facts(job) and public.keep == 1, "decode() should give the six facts and the keep bit"
        relabelled = proof.read({**file, "readable": {"facts": {"pay_top_php_month": 999999}, "keep": 0}}, job.url)
        assert relabelled.facts == public.facts and relabelled.keep == 1, \
            "the 'readable' copy in a proof file is a label: read the values from the calldata only"

    def refused(calldata: str, what: str) -> None:
        try:
            chain.decode(calldata)
        except chain.CalldataError:
            return
        raise AssertionError(f"decode() should refuse {what}")

    data = bytes.fromhex(good[2:])
    word = lambda n: n.to_bytes(32, "big")
    length = int.from_bytes(data[68:100], "big")
    proof_bytes, tail = data[100: 100 + length], data[100 + length:]
    values = [int.from_bytes(tail[32 + i * 32: 64 + i * 32], "big") for i in range(9)]
    # The decoy: a list with the pay raised sits where a careless reader looks (right after the proof);
    # the real list comes after it, and the offset word points the contract at the real one.
    fake = values[:7] + [120000, values[8]]
    real_at = 3 * 32 + length + 32 * (1 + len(fake))
    decoy = (data[:4] + word(0x40) + word(real_at) + word(length) + proof_bytes + word(9) + b"".join(map(word, fake))
             + word(9) + b"".join(map(word, values)) + word(0))
    refused("0x" + decoy.hex(), "a decoy list of public values in front of the real one")
    refused(good[:-1] + ("1" if good[-1] != "1" else "2"), "a changed last character (the trailing word)")
    refused(good + "00" * 32, "extra bytes after the end")
    refused("0xdeadbeef" + good[10:], "another function selector")
    refused(with_public_value(good, 8, 2), "a keep bit that is neither 0 nor 1")
    refused(with_public_value(good, 7, 2**28), "a pay fact too large for the circuit")
    refused("0x" + (data[:100 + length] + word(8) + b"".join(map(word, values[:8])) + word(0)).hex(), "eight public values")
    refused("not hex at all", "text that is not hex")
    with scratch():
        damaged = proof.read({**file, "calldata": "0x" + decoy.hex()}, job.url)
        result = proof.check(damaged, job.company, chain.now())
    assert damaged.damaged and not result.ok and proof.badge(result) == "REJECTED", \
        "a proof file whose bytes can't be decoded is REJECTED before any chain call"


@offline(3)
def no_answer_is_not_checked_never_rejected():
    """A timeout, an empty result or any other error is 'not checked': never a rejection, never an acceptance."""
    import httpx
    from job_hunt import chain, proof, settings
    job = job_of(1)
    good = proof_data(job.id)["calldata"]
    with scratch() as tmp:
        employer = proof.addresses_for(job.company)[0]
        # Cached mode: a proof, or an address, that nobody recorded an answer for.
        unknown = chain.accepts(flip_byte(good, at=500))
        assert unknown.status == "not checked", \
            f"cached mode has no answer for an edited proof: it is 'not checked', not '{unknown.status}'"
        assert "CHAIN_MODE=live" in unknown.detail, "the message should say how to ask Prismo: CHAIN_MODE=live"
        assert chain.registered("0x" + "12" * 20, job.posting_id).status == "not checked"
        # Live mode before the contracts are deployed: there is no address to call, so nothing is called.
        waiting = {**json.loads((ROOT / "chain.json").read_text(encoding="utf-8")), "verifier": None, "registry": None}
        (tmp / "chain.json").write_text(json.dumps(waiting), encoding="utf-8")
        settings.CHAIN_MODE, settings.CHAIN_JSON = "live", tmp / "chain.json"
        with mock.patch.object(chain, "client", side_effect=AssertionError("there is no address to call")):
            verdict, lookup = chain.accepts(good), chain.registered(employer, job.posting_id)
        assert verdict.status == lookup.status == "not checked" and "not deployed" in verdict.detail, \
            "live mode with no addresses in chain.json should say: not checked, the contracts are not deployed yet"
        # Live mode, against a node that fails in every way a real one can.
        failures = {"an empty result (no contract at that address)": {"result": "0x"},
                    "a timeout": httpx.ReadTimeout("timed out"),
                    "no connection": httpx.ConnectError("no route to host"),
                    "another node error (out of gas)": OUT_OF_GAS,
                    "a reply that is not JSON": "<html>502 Bad Gateway</html>",
                    "a result that is not the word for 1": {"result": "0x" + "00" * 32}}
        for what, reply in failures.items():
            with fake_glassnet(verifier=reply, registry=reply):
                verdict, lookup = chain.accepts(good), chain.registered(employer, job.posting_id)
            assert verdict.status == "not checked" and verdict.detail, \
                f"{what} from the verifier must be 'not checked', got '{verdict.status}'"
            assert lookup.status == "not checked" and lookup.detail, \
                f"{what} from the registry must be 'not checked', got '{lookup.status}'"
        with fake_glassnet(verifier=REVERTED):
            assert chain.accepts(good).rejected, "only 'execution reverted' is a rejection"
        with fake_glassnet(verifier={"result": TRUE_WORD}):
            assert chain.accepts(good).accepted, "only the 32-byte word for 1 is an acceptance"
        with fake_glassnet(chain_id=1) as elsewhere:
            verdict = chain.accepts(good)
        assert verdict.status == "not checked" and "Glassnet" in verdict.detail and not elsewhere.asked(FAKE_VERIFIER), \
            "an RPC address that is not Glassnet (another chain id) must not be asked about a proof"


@offline(3)
def live_mode_only_reads_the_chain():
    from job_hunt import chain, proof
    job = job_of(1)
    good = proof_data(job.id)["calldata"]
    with scratch(), fake_glassnet() as node:
        employer = proof.addresses_for(job.company)[0]
        verdict = chain.accepts(good)
        lookup = chain.registered(employer.swapcase(), job.posting_id)   # addresses compare without their capitals
        nothing = chain.registered(employer, "0x" + "00" * 32)
    assert verdict.accepted, f"the fake node replays Glassnet's 'accepted'; got '{verdict.status}': {verdict.detail}"
    methods = [c.method for c in node.calls]
    assert set(methods) == {"eth_chainId", "eth_blockNumber", "eth_call"} and methods.count("eth_chainId") == 1, \
        f"live mode needs eth_chainId once, the newest block, and eth_call per question, and nothing else; it sent {methods}"
    assert all(c.url.startswith(FAKE_RPC) for c in node.calls), "every request goes to GLASSNET_RPC_URL"
    pinned = node.asked(FAKE_VERIFIER)[0].params[1]
    assert node.asked(FAKE_VERIFIER)[0].params == [{"to": FAKE_VERIFIER, "data": good}, pinned] and pinned == hex(node.now), \
        'the verify call is eth_call [{"to": verifier, "data": calldata}, <the newest block, pinned>]'
    assert all(c.params[1] == pinned for c in node.calls if c.method == "eth_call"), "every read of a run is at the same block"
    asked = node.asked(FAKE_REGISTRY)[0].params[0]["data"]
    assert asked == "0x7b82d74e" + employer[2:].lower().rjust(64, "0") + job.posting_id[2:], \
        "the registry call is the selector of get(address,bytes32), the address padded to 32 bytes, then the posting id"
    record = lookup.record
    assert lookup.status == "found" and record.employer == employer.lower() and record.title_hash == job.title_hash \
        and record.facts == [1, 1, 0, 0, 1, 100000] and record.registered_at <= record.confirmed_at, \
        "the ten words of a record are: employer, registeredAt, confirmedAt, titleHash, then the six facts"
    assert nothing.status == "nothing registered" and nothing.record is None, "ten zero words mean nothing is registered"


@offline(3)
def todo7_verify_three_checks():
    """Three planted failures, each caught by its own check: an edited byte, another registrant, an old record."""
    import httpx
    from job_hunt import chain, proof
    job = job_of(1)
    with scratch():
        now = chain.now()
        try:
            good = proof.verify(sample_proof(1), job.company, now)
        except NotImplementedError:
            todo("TODO 7: write the three checks of verify() in job_hunt/proof.py")
        assert good is not None, returned_none(proof.verify)
        assert good.ok and good.check == 0, \
            f"the sample proof should pass all three checks; check {good.check} said: {good.reason}"
        assert proof.verify(sample_proof(1), "bituin  LABS", now).ok, "use addresses_for(company): it ignores capitals and spacing"

        # Check 1. One byte of the proof edited: it still decodes, and only the verifier can tell.
        edited = sample_proof(1, calldata=flip_byte(proof_data(job.id)["calldata"]))
        assert not edited.damaged and edited.facts == sample_proof(1).facts
        forged = proof.verify(edited, job.company, now)
        assert not forged.ok and forged.check == 1, \
            f"one edited byte: the verifier rejects it, so check 1 should fail; got check {forged.check}"

        # Check 2. Another address claiming the company: the job board proved and registered its own
        # copy of the Bituin Labs job. The proof is real; the registrant is not Bituin Labs.
        repost = proof.read(proof_data("planted/repost-by-the-job-board"), case(9)["url"])
        assert chain.accepts(repost.calldata).accepted and proof.verify(repost, "TrabahoBoard", now).ok
        claimed = proof.verify(repost, "Bituin Labs", now)
        assert not claimed.ok and claimed.check == 2, \
            f"a posting registered by the job board's address is not Bituin Labs': check 2 should fail; got check {claimed.check}"
        unlisted = proof.verify(sample_proof(1), "Bituin Labs Hiring Partners", now)
        assert not unlisted.ok and unlisted.check == 2, "a company that employers.json does not list fails check 2"

        # Check 3. Nine days after the employer last confirmed it, and never confirmed again.
        confirmed = chain.registered(proof.addresses_for(job.company)[0], job.posting_id).record.confirmed_at
        old = proof.verify(sample_proof(1), job.company, confirmed + timedelta(days=9))
        assert not old.ok and old.check == 3, f"a record last confirmed 9 days ago is stale: check 3 should fail; got check {old.check}"
        assert "9 days" in old.reason, f"say how old it is; the reason was: {old.reason}"
        assert proof.verify(sample_proof(1), job.company, confirmed + timedelta(hours=70)).ok, "72 hours is the limit, not less"
        both = proof.verify(edited, job.company, confirmed + timedelta(days=9))
        assert both.check == 1, "the checks run in order: an edited proof fails check 1 before its age is looked at"

        for result, want in ((good, "PROVEN"), (forged, "REJECTED"), (claimed, "UNVERIFIED ORIGIN"), (old, "STALE")):
            assert proof.badge(result) == want

        # The same checks through live mode's code, against the fake node.
        with fake_glassnet():
            assert proof.verify(sample_proof(1), job.company, chain.now()).ok
            assert proof.verify(edited, job.company, chain.now()).check == 1
        with fake_glassnet(days_old=9):
            assert proof.verify(sample_proof(1), job.company, chain.now()).check == 3, "live mode judges age by the clock"
        # No answer is never a yes and never a no.
        for script in ({"verifier": httpx.ReadTimeout("timed out")}, {"verifier": {"result": "0x"}},
                       {"registry": httpx.ReadTimeout("timed out")}, {"registry": {"result": "0x"}}):
            with fake_glassnet(**script):
                unanswered = proof.check(sample_proof(1), job.company, chain.now())
            assert unanswered.not_checked and proof.badge(unanswered) == "NOT CHECKED", \
                f"when Prismo gives no answer the badge is NOT CHECKED, not {proof.badge(unanswered)}. " \
                "Use accepted(proof) and registered(proof, addresses): they raise NotChecked for you"


@offline(3)
def a_proof_must_say_fit_for_the_pinned_profile():
    """'Accepted' is not 'fit'. The verifier also accepts a proof that says keep = 0, and one about another profile."""
    from job_hunt import chain, jobs, proof, settings
    with scratch() as tmp:
        now = chain.now()
        # A proof about another profile. The verifier accepts it, and the facts are Bituin Labs' own.
        other = proof.read(proof_data("planted/another-profile"), case(1)["url"])
        try:
            alone = proof.verify(other, "Bituin Labs", now)
        except NotImplementedError:
            todo("this check needs TODO 7 (verify in job_hunt/proof.py) first")
        if alone is None:
            todo("this check needs TODO 7 (verify in job_hunt/proof.py) first")
        assert chain.accepts(other.calldata).accepted and alone.ok, "the three checks alone pass for this proof"
        result = proof.check(other, "Bituin Labs", now)
        assert not result.ok and proof.badge(result) != "PROVEN" and "profile" in result.reason, \
            "a proof about another profile than the one pinned in chain.json must never be PROVEN"

        # A proof that says keep = 0, on a node where everything else is in order:
        # the verifier accepts it, the employer registered exactly these facts, and the record is fresh.
        sinag = job_of(2)
        said_no = proof.read(proof_data("planted/keep-0-night-shift"), sinag.url)
        assert said_no.keep == 0 and said_no.facts == jobs.facts(sinag)
        address = "0x" + "c3" * 20
        book = json.loads((ROOT / "employers.json").read_text(encoding="utf-8"))
        book["employers"][sinag.company] = {"addresses": [address], "checked": "made up for this check"}
        settings.EMPLOYERS_JSON = tmp / "employers.json"
        settings.EMPLOYERS_JSON.write_text(json.dumps(book), encoding="utf-8")
        with fake_glassnet(records={(address, sinag.posting_id): (said_no.facts, sinag.title_hash)}) as node:
            assert proof.verify(said_no, sinag.company, chain.now()).ok, "the three checks alone pass for this proof too"
            node.calls.clear()
            result = proof.check(said_no, sinag.company, chain.now())
        assert not result.ok and proof.badge(result) != "PROVEN" and "keep = 0" in result.reason, \
            "a proof that says the posting FAILS the profile (keep = 0) must never be PROVEN"
        assert not node.calls, "keep = 0 is read from the proof's own bytes: no chain call is needed to turn it down"


@offline(3)
def todo8_ground_every_field():
    """The fourth planted failure: a pay line the proof does not back up is downgraded."""
    from job_hunt import chain, ground, proof

    def proven(n: int):
        """The sample proof with its registry record attached, the way check 2 leaves it."""
        job, found = job_of(n), sample_proof(n)
        found.record = chain.registered(proof.addresses_for(job.company)[0], job.posting_id).record
        return found

    with scratch():
        first = ground.ground(job_of(1), proven(1))
        assert first is not None, returned_none(ground.ground)
        if not first.proven and not first.unproven:
            todo("TODO 8: write the loop of ground() in job_hunt/ground.py")
        for n, names in PROVEN_FIELDS.items():
            job = job_of(n)
            got = ground.ground(job, proven(n))
            assert got.proven == names and got.unproven == [] and job.downgraded == [], \
                f"#{n} {job.company}: expected {names} proven and nothing downgraded; got proven {got.proven}, " \
                f"unproven {got.unproven}. Skip a field the job does not state: if not job.claims(field): continue"
        # Case 12: the saved job says PHP 165,000; the proof says 65,000.
        misread = job_of(8, **json.loads(json.dumps(case(12)["tamper"])))
        got = ground.ground(misread, proven(8))
        assert got.unproven == ["pay"] and got.proven == ["title", "setup"], \
            f"a pay figure the proof does not show is unproven; got proven {got.proven}, unproven {got.unproven}"
        assert not misread.pay_listed and misread.pay_max == 0 and misread.downgraded == ["pay"], \
            "downgrade what is unproven: job.downgrade(field), so the pay becomes 'not listed', never a guess"
        renamed = job_of(1, title="Senior AI Engineer")
        assert ground.ground(renamed, proven(1)).unproven == ["title"] and renamed.title == "Unclear", \
            "a title the employer did not register is unproven"
        other_shift = job_of(1, shift="Flexible")
        assert ground.ground(other_shift, proven(1)).unproven == ["shift"] and other_shift.shift == "Unclear"
        closed = job_of(1, still_open=False)
        assert ground.ground(closed, proven(1)).unproven == ["status"] and closed.still_open, \
            "a job saved as closed, when the proof says open, is unproven too"


@offline(3)
def step4_puts_a_badge_on_every_match():
    """The whole pipeline with the scripted Hunter, then step 4 on the recorded answers."""
    from agno.agent import Agent
    import hunt
    from job_hunt import settings
    need_hunter_tools(), need_save_job(), need_scoring(), need_proof_checks()
    said = []
    with scratch() as tmp, mock.patch.object(Agent, "run", scripted_hunter()):
        out = hunt.hunt_jobs(say=said.append)
        reloaded = hunt.load_shortlist()
        text = "\n".join(said + hunt.shortlist_lines(out))
        # Jobs nobody proved.
        settings.PROOFS_DIR = tmp / "no-proofs-here"
        bare_said = []
        bare = hunt.hunt_jobs(say=bare_said.append)
        # Your wants are not the sample profile the proofs were made for.
        settings.PROOFS_DIR = ROOT / "proofs"
        mine = json.loads((SAMPLE_ME / "wants.json").read_text(encoding="utf-8"))
        mine["setup"] = ["Remote", "Hybrid"]
        settings.WANTS_JSON = tmp / "wants.json"
        settings.WANTS_JSON.write_text(json.dumps(mine), encoding="utf-8")
        others = hunt.hunt_jobs(say=quiet)
    assert out.status == "ok", f"the hunt stopped: {out.reply}"
    problems = [f"#{c['id']} {c['tests']}: {p}" for c in posting_cases() if (p := judge(c, out, exact=True, badges=True))]
    assert not problems, "; ".join(problems)
    assert [(m.job.company, m.score, m.badge) for m in out.shortlist] == \
        [("Bituin Labs", 86, "PROVEN"), ("Daloy Health", 64, "PROVEN"), ("Alon Digital", 58, "PROVEN")]
    for n, m in zip(PROVEN_FIELDS, out.shortlist):
        assert m.proven == PROVEN_FIELDS[n] and not m.unproven, f"{m.job.company}: proven fields {m.proven}"
        assert m.registrant.startswith(m.job.company) and m.confirmed_at, "the badge line needs who registered it, and when"
    assert not out.rejected
    assert [(m.badge, m.proven, m.registrant) for m in reloaded] == [(m.badge, m.proven, m.registrant) for m in out.shortlist], \
        "the badges should be saved with the shortlist, for --share and the browser page"
    for part in ("4. Proof (code): 3 proofs checked with recorded answers from Prismo Glassnet",
                 "PROVEN  registered by Bituin Labs (0x", ": title, pay, setup, shift, PH OK",
                 "PROVEN  registered by Daloy Health (0x", ": title, setup, shift, PH OK",
                 "PROVEN  registered by Alon Digital (0x", ": title, pay, setup",
                 "the copy on www.trabaho-board.example.com is UNVERIFIED ORIGIN: it was registered by TrabahoBoard, "
                 "not by Bituin Labs",
                 "tried to give the agent instructions", "Dropped 6:", "USD pay below floor (1)"):
        assert part in text, f"the printed run is missing: {part}"
    assert all(m.badge == "NO PROOF" for m in bare.shortlist) and "no job on this shortlist has a proof file" in bare_said[-1], \
        "a job without a proof file is NO PROOF: not proven, not rejected, and still on the list"
    assert [m.badge for m in others.shortlist] == ["PROVEN"] * 3 and \
        all(any("not yours" in note for note in m.notes) for m in others.shortlist), \
        "with wants that differ from the sample profile, each proven job should say whose profile the proof is about"
    print("      " + ", ".join(f"{m.badge} {m.job.company}" for m in out.shortlist)
          + "; the repost: " + out.shortlist[0].reposts[0]["badge"])


@offline(3)
def an_edited_proof_is_never_shown_as_proven():
    """The demo move: change a proof file, run the hunt again. What happens depends on what was changed."""
    from agno.agent import Agent
    import hunt
    from job_hunt import settings
    need_hunter_tools(), need_save_job(), need_scoring(), need_proof_checks()
    job = job_of(1)
    good = proof_data(job.id)["calldata"]

    def hunt_with(tmp: Path, change, live: bool = False):
        settings.PROOFS_DIR = planted(tmp, **{job.id: change})
        said = []
        with fake_glassnet() if live else contextlib.nullcontext():
            out = hunt.hunt_jobs(say=said.append)
        first = out.shortlist[0] if out.shortlist else None
        return out, first, "\n".join(said + hunt.shortlist_lines(out))

    def removed(out) -> bool:
        return [m.job.company for m in out.shortlist] == ["Daloy Health", "Alon Digital"] and \
            [(m.job.company, m.badge) for m in out.rejected] == [("Bituin Labs", "REJECTED")]

    with scratch() as tmp, mock.patch.object(Agent, "run", scripted_hunter()):
        # A label, or the readable copy beside the proof: nothing that is proven has changed.
        out, first, _ = hunt_with(tmp, {"company": "Somebody Else", "readable": {"facts": {"pay_top_php_month": 999999}}})
        assert first.badge == "PROVEN" and first.job.pay_max == 100000, \
            "editing a label or the 'readable' copy changes nothing: only the calldata is the proof"
        # One byte inside the proof, and the pay raised in its public values: Glassnet's recorded answer is a rejection.
        for edit in (flip_byte(good), with_public_value(good, 7, 120000)):
            out, _, text = hunt_with(tmp, {"calldata": edit})
            assert removed(out), "a proof the verifier rejects is REJECTED, and the job leaves the shortlist"
            assert "removed, REJECTED: Junior AI Engineer, Bituin Labs" in text and \
                "Removed: Junior AI Engineer, Bituin Labs. REJECTED" in text, "say that the job was removed, and why"
        # The stage demo: one character of the proof file changed by hand (186a0 -> 286a0, the proven pay).
        # The host recorded Glassnet's answer to exactly this file, so it is REJECTED offline as well as live.
        staged = stage_edit((ROOT / "proofs" / f"{job.id}.json").read_text(encoding="utf-8"))
        for live in (False, True):
            out, _, text = hunt_with(tmp, staged, live)
            assert removed(out) and "removed, REJECTED: Junior AI Engineer, Bituin Labs" in text, \
                f"the stage edit must be REJECTED in {'live' if live else 'cached'} mode. {HOST_FIX}"
        # An edit nobody recorded an answer for. Cached mode can't know, and says so; live mode asks, and is told no.
        unrecorded = {"calldata": flip_byte(good, at=777)}
        out, first, text = hunt_with(tmp, unrecorded)
        assert first.job.company == "Bituin Labs" and first.badge == "NOT CHECKED" and not first.proven and not out.rejected, \
            "cached mode has no answer for an edited proof: the job stays, as NOT CHECKED, with nothing proven"
        assert "1 not checked" in text and "CHAIN_MODE=live" in text, "say how to get an answer: CHAIN_MODE=live"
        out, _, text = hunt_with(tmp, unrecorded, live=True)
        assert removed(out) and "3 proofs checked live on Prismo Glassnet" in text, \
            "asked live, the verifier rejects the edited proof and the job is removed"
        # The last character is outside what the contract reads; the strict decoder refuses it, in both modes.
        for live in (False, True):
            out, _, text = hunt_with(tmp, {"calldata": good[:-1] + ("1" if good[-1] != "1" else "2")}, live)
            assert removed(out) and "damaged or was edited" in text
        # A file that is no longer JSON at all.
        out, _, _ = hunt_with(tmp, "{ not JSON any more")
        assert removed(out), "a proof file that can't be read is REJECTED too"


@offline(3)
def cases_11_and_12_the_two_tampered_proofs():
    import hunt
    need_scoring(), need_proof_checks()
    resume, wants = sample()
    with scratch():
        saved = [job_of(1), job_of(6), job_of(8)]
        for c in (case(11), case(12)):
            problem, happened = judge_proof_case(c, saved, exact=True)
            assert not problem, f"#{c['id']} {c['tests']}: {problem}"
            print(f"      #{c['id']} {c['tests']}: {happened}")
        # Scored again means ranked again: the misread job falls behind one that nobody proved.
        rival = job_of(6, company="Tala Clinic", setup="Unclear", evidence={"setup": ""})
        misread = job_of(8, **json.loads(json.dumps(case(12)["tamper"])))
        shortlist, _ = hunt.rank([misread, rival], resume, wants)
        assert [(m.job.company, m.score) for m in shortlist] == [("Alon Digital", 58), ("Tala Clinic", 56)]
        said = []
        after = hunt.prove(shortlist, resume, wants, say=said.append)
        lines = "\n".join(said + [line for n, m in enumerate(after, 1) for line in hunt._match_lines(n, m, 30)])
    assert [(m.job.company, m.score, m.badge) for m in after] == \
        [("Tala Clinic", 56, "NO PROOF"), ("Alon Digital", 48, "PARTLY PROVEN")], \
        "a downgraded job is scored again and the list is ranked again"
    for part in ("marked Unclear, the proof says otherwise: pay of Prompt Engineer, Alon Digital",
                 "PARTLY PROVEN  registered by Alon Digital (0x", ": title, setup (not proven: pay)",
                 "pay not listed (check this)"):
        assert part in lines, f"the printed run is missing: {part}"


@offline(3)
def share_and_verify_run_every_check_again():
    from agno.agent import Agent
    import hunt
    need_hunter_tools(), need_save_job(), need_scoring(), need_proof_checks()

    def verify(path) -> tuple[int, str]:
        said = []
        return hunt.verify_file(str(path), say=said.append), "\n".join(said)

    with scratch() as tmp, mock.patch.object(Agent, "run", scripted_hunter()):
        hunt.hunt_jobs(say=quiet)
        said = []
        assert hunt.share(1, say=said.append) == 0, "--share 1 should write the top match to out/"
        shared = tmp / "out" / "share-bituin-labs-junior-ai-engineer.json"
        assert shared.exists() and f"Saved: out/{shared.name}" in said[0]
        bundle = json.loads(shared.read_text(encoding="utf-8"))
        assert bundle["job"]["evidence"]["pay"] and bundle["proof"]["calldata"].startswith("0x1e8e1e13"), \
            "a shared file holds the job, its quotes and its proof"
        assert hunt.share(7, say=quiet) == 1, "there is no match number 7"

        code, text = verify(shared)
        assert code == 0 and "PROVEN  registered by Bituin Labs (0x" in text, f"the shared file should verify as PROVEN:\n{text}"
        code, text = verify(ROOT / "proofs" / "bituin-labs-junior-ai-engineer.json")
        assert code == 0 and "PROVEN" in text and "pay up to PHP 100,000 a month" in text, \
            f"a sample proof file should verify, and say what it proves:\n{text}"
        # A shared file is checked, never believed: a changed pay, then a changed link.
        richer = json.loads(json.dumps(bundle))
        richer["job"].update(pay_min=165000, pay_max=165000)
        (tmp / "richer.json").write_text(json.dumps(richer), encoding="utf-8")
        code, text = verify(tmp / "richer.json")
        assert code == 0 and "PARTLY PROVEN" in text and "(not proven: pay)" in text, \
            f"a shared job whose pay is not the proven pay is PARTLY PROVEN:\n{text}"
        phish = json.loads(json.dumps(bundle))
        phish["job"].update(url="https://bituin-labs.example.co/apply", links=["https://bituin-labs.example.co/apply"])
        (tmp / "phish.json").write_text(json.dumps(phish), encoding="utf-8")
        code, text = verify(tmp / "phish.json")
        assert code == 1 and "NOT CHECKED" in text, \
            f"nobody recorded an answer about that link, so cached mode says NOT CHECKED, never PROVEN:\n{text}"
        with fake_glassnet():
            code, text = verify(tmp / "phish.json")
        assert code == 1 and "UNVERIFIED ORIGIN" in text, \
            f"the posting id comes from the job's own link, so a real proof under another link is UNVERIFIED ORIGIN:\n{text}"
        # The planted proofs: real proofs that must not pass.
        code, text = verify(ROOT / "proofs" / "planted" / "repost-by-the-job-board.json")
        assert code == 1 and "UNVERIFIED ORIGIN" in text, f"the job board's proof is not the employer's:\n{text}"
        code, text = verify(ROOT / "proofs" / "planted" / "keep-0-night-shift.json")
        assert code == 1 and "REJECTED" in text and "does NOT pass" in text, f"a keep = 0 proof is no proof of fit:\n{text}"
        assert verify(tmp / "nothing-here.json")[0] == 1


# ---------------------------------------------------------------- Phase 3: real jobs, vouched for by the curator

@offline(3)
def a_real_job_the_curator_registered_is_curated_proof():
    """No employer registers a real job for us. The curator read it and registered its facts: CURATED PROOF, never PROVEN."""
    import hunt
    from job_hunt import chain, jobs, proof, settings
    need_scoring(), need_proof_checks()
    resume, wants = sample()
    job = real_job()
    facts = jobs.facts(job)
    records = {(CURATOR, job.posting_id): (facts, job.title_hash)}
    with scratch() as tmp:
        with_curator(tmp, job)
        assert proof.load(job).facts == facts
        with fake_glassnet(records=records):
            said = []
            m = hunt.prove([hunt.Match(job, 70)], resume, wants, say=said.append)[0]
            misread = hunt.Match(real_job(pay_min=150000, pay_max=165000), 70)
            hunt.check_match(misread, proof.load(misread.job), chain.now())
        line = hunt.badge_line(m)
        # Cached mode: the same badge, from a recording that holds the curator's answer.
        cache = recorded_answers()
        at = int(datetime.fromisoformat(cache["recorded_at"].replace("Z", "+00:00")).timestamp())
        words = [int(CURATOR, 16), at - 7200, at - 3600, int(job.title_hash, 16), *facts]
        cache["registry_answers"][f"{CURATOR}/{job.posting_id}"] = {
            "what": "the curator: registered", "response": {"jsonrpc": "2.0", "result": "0x" + "".join(f"{w:064x}" for w in words)}}
        settings.CHAIN_CACHE = tmp / "glassnet.json"
        settings.CHAIN_CACHE.write_text(json.dumps(cache), encoding="utf-8")
        cached = hunt.Match(real_job(), 70)
        hunt.check_match(cached, proof.load(cached.job), chain.now())
    assert m.badge == "CURATED PROOF" and m.curated, f"a real job the curator registered is CURATED PROOF; got {m.badge}: {m.reason}"
    assert m.registrant.startswith(f"{CURATOR_NAME} (0x") and "not by Kalye Analytics" in m.reason, \
        f"the badge names the curator, and says the employer did not register it: {m.registrant}; {m.reason}"
    assert m.proven == ["title", "setup", "open_to_ph", "shift", "pay"], "grounding runs for a curated job as for a proven one"
    assert f"CURATED PROOF  registered by {CURATOR_NAME} (0x" in line and ": title, pay, setup, shift, PH OK" in line, line
    assert "CURATED PROOF, registered by the curator, not by the employer" in "\n".join(said)
    assert misread.badge == "CURATED PROOF" and misread.unproven == ["pay"] and "(not proven: pay)" in hunt.badge_line(misread), \
        "a field the curator's facts do not back is downgraded, and the badge stays CURATED PROOF"
    assert (cached.badge, cached.proven, cached.registrant) == (m.badge, m.proven, m.registrant), \
        f"cached mode should give the same badge as live: {cached.badge}, {cached.reason}"
    print(f"      {line}")


@offline(3)
def the_employers_own_record_wins_over_the_curator():
    from job_hunt import chain, jobs, proof
    need_proof_checks()
    job = real_job()
    facts, own = jobs.facts(job), "0x" + "e1" * 20
    with scratch() as tmp:
        with_curator(tmp, job, {job.company: [own]})
        both = {(CURATOR, job.posting_id): (facts, job.title_hash), (own, job.posting_id): (facts, job.title_hash)}
        with fake_glassnet(records=both):
            same = proof.check(proof.load(job), job.company, chain.now())
            record = chain.registered(own, job.posting_id).record
        other = {(CURATOR, job.posting_id): (facts, job.title_hash), (own, job.posting_id): (facts[:5] + [90000], job.title_hash)}
        with fake_glassnet(records=other):
            found = proof.load(job)
            differs = proof.check(found, job.company, chain.now())
    assert proof.badge(same) == "PROVEN" and not same.curated and record is not None, \
        f"when the employer registered the same facts too, its own record wins: PROVEN, not {proof.badge(same)}"
    assert proof.badge(differs) == "UNVERIFIED ORIGIN" and not differs.curated and found.record is None, \
        f"an employer who registered other facts is never overruled by the curator; got {proof.badge(differs)}"
    assert "wins" in differs.reason, f"say why: {differs.reason}"


@offline(3)
def a_stale_or_different_curator_record_does_not_count():
    import hunt
    from job_hunt import chain, jobs, proof
    need_proof_checks()
    job = real_job()
    facts = jobs.facts(job)
    with scratch() as tmp:
        with_curator(tmp, job)
        with fake_glassnet(records={(CURATOR, job.posting_id): (facts, job.title_hash)}):
            confirmed = chain.registered(CURATOR, job.posting_id).record.confirmed_at
            old = hunt.Match(job, 0)
            hunt.check_match(old, proof.load(job), confirmed + timedelta(days=9))
            limit = proof.check(proof.load(job), job.company, confirmed + timedelta(hours=70))
        with fake_glassnet(records={(CURATOR, job.posting_id): (facts, job.title_hash)}, days_old=9):
            aged = proof.check(proof.load(job), job.company, chain.now())
        with fake_glassnet(records={(CURATOR, job.posting_id): (facts[:5] + [120000], job.title_hash)}):
            other = proof.check(proof.load(job), job.company, chain.now())
    assert old.badge == "STALE" and old.curated and "9 days" in old.reason and "curator" in old.reason, \
        f"a curator record last confirmed 9 days ago is STALE, the same 72-hour rule; got {old.badge}: {old.reason}"
    assert hunt.badge_line(old).startswith(f"STALE  registered by {CURATOR_NAME} (0x"), hunt.badge_line(old)
    assert proof.badge(limit) == "CURATED PROOF" and proof.badge(aged) == "STALE", "72 hours is the limit, live mode by the clock"
    assert proof.badge(other) == "UNVERIFIED ORIGIN" and not other.curated, \
        f"a curator record that holds other facts than the proof does not count; got {proof.badge(other)}"


@offline(3)
def a_curator_is_never_an_employer():
    from job_hunt import chain, jobs, proof, settings
    need_proof_checks()
    job = real_job()
    with scratch() as tmp:
        listed = proof.employers()
        mixed = {a.lower() for addresses in listed.values() for a in addresses} & \
            {a.lower() for a in proof.curator_addresses()}
        assert "curators" in json.loads(settings.EMPLOYERS_JSON.read_text(encoding="utf-8")) and not mixed, \
            "employers.json keeps its curators in their own part, apart from every company"
        # Somebody listed the curator's address under the company as well.
        with_curator(tmp, job, {job.company: ["0x" + CURATOR[2:].upper()]})
        with fake_glassnet(records={(CURATOR, job.posting_id): (jobs.facts(job), job.title_hash)}):
            now = chain.now()
            as_company = proof.verify(proof.load(job), job.company, now)
            as_itself = proof.verify(proof.load(job), CURATOR_NAME, now)
            found = proof.load(job)
            result = proof.check(found, job.company, now)
        assert proof.addresses_for(job.company) == [] and proof.addresses_for(CURATOR_NAME) == [], \
            "addresses_for never hands a curator's address to check 2"
        named = proof.registrant(found.record) if found.record else ""
    assert as_company.check == 2 and as_itself.check == 2, "a curator's record never passes check 2 as an employer's"
    assert proof.badge(result) == "CURATED PROOF" and named.startswith(CURATOR_NAME), \
        f"it stays the curator's word, named as the curator: {proof.badge(result)}, {named}"


@offline(3)
def curate_writes_the_manifest_for_the_prover():
    """python hunt.py --curate (host only): the last hunt's real jobs, as numbers, for prover/curate.py."""
    import hunt
    from job_hunt import jobs, score, settings
    need_scoring()
    job = real_job()
    onsite = real_job(url="https://careers.kalye-analytics.example/jobs/data-analyst-makati", title="Data Analyst",
                      setup="Onsite", evidence={"title": "Data Analyst", "setup": "Onsite in Makati"})
    bituin = job_of(1)                  # a sample job: its employer's proof is in proofs/ already
    with scratch() as tmp:
        jobs.save([job, onsite, bituin])
        hunt.save_shortlist([hunt.Match(job, 80), hunt.Match(onsite, 60), hunt.Match(bituin, 86)])
        nowhere = []
        refused_here = hunt.curate(say=nowhere.append)
        settings.CURATED_JSON.parent.mkdir(parents=True)
        said = []
        code = hunt.curate(say=said.append)
        written = json.loads(settings.CURATED_JSON.read_text(encoding="utf-8"))
        # Other wants than the sample profile's: refused, and nothing is written.
        settings.CURATED_JSON.unlink()
        mine = json.loads((SAMPLE_ME / "wants.json").read_text(encoding="utf-8"))
        mine["pay_floor_php_month"] = 50000
        settings.WANTS_JSON = tmp / "wants.json"
        settings.WANTS_JSON.write_text(json.dumps(mine), encoding="utf-8")
        changed = []
        refused = hunt.curate(say=changed.append)
        kept_out = settings.CURATED_JSON.exists()
    text = "\n".join(said)
    assert refused_here == 1 and "host" in nowhere[-1], "with no prover/ folder (the starter), --curate says it is for the host"
    assert code == 0, f"--curate should write the manifest:\n{text}"
    rows = written["postings"]
    assert [r["job_id"] for r in rows] == [job.id], f"only the job that can get a Proof of Fit is written; got {rows}"
    row = rows[0]
    assert (row["company"], row["title"], row["url"], row["posting_id"], row["title_hash"]) == \
        (job.company, job.title, job.url, job.posting_id, job.title_hash), "each job: company, title, link, posting id, title hash"
    assert list(row["facts"]) == list(jobs.FACT_FIELDS) and list(row["facts"].values()) == jobs.facts(job) and row["keep"] == 1
    assert written["usd_to_php"] == CHECK_RATE and written["profile"] == \
        dict(zip(score.PROFILE_FIELDS, score.profile_vector(sample()[1]))), "the rate used, and the pinned profile as numbers"
    why = {r["job_id"]: r["why"] for r in written["left_out"]}
    assert "keep = 0" in why.get(onsite.id, "") and "onsite" in why[onsite.id], f"say why a job is left out: {why}"
    assert "proof file" in why.get(bituin.id, ""), "a job with its employer's proof is never handed to the curator"
    assert "left out: Data Analyst, Kalye Analytics" in text
    assert refused == 1 and not kept_out and "pinned" in changed[-1], \
        f"--curate refuses wants that are not the sample profile, and says why:\n{changed}"


@offline(3)
def recorded_answers_cover_every_proof_file():
    """Coverage, not counts: whatever the host proved (the samples, and any curated real job), cached mode can check it."""
    import hunt
    from job_hunt import chain, proof
    with scratch():
        vouching = {a.lower() for a in proof.curator_addresses()}
        files = sorted((ROOT / "proofs").glob("*.json"))
        for path in files:
            calldata = json.loads(path.read_text(encoding="utf-8")).get("calldata", "")
            assert chain.accepts(calldata).accepted, f"no recorded 'accepted' for proofs/{path.name}. {HOST_FIX}"
        curated = [p for p in files if str(json.loads(p.read_text(encoding="utf-8")).get("employer", "")).lower() in vouching]
        if curated:
            need_proof_checks()
        for path in curated:
            said = []
            hunt.verify_file(str(path), say=said.append)
            assert any(line.startswith("CURATED PROOF") for line in said), \
                f"proofs/{path.name} is the curator's, and cached mode does not say CURATED PROOF:\n" + "\n".join(said) + f"\n{HOST_FIX}"
    print(f"      {len(files)} proof files, {len(curated)} of them curated")


# ---------------------------------------------------------------- Phase 3: every proof links to its transaction

@offline(3)
def every_proven_job_links_to_its_transaction_on_the_explorer():
    """The badge line, the repost note, --share, --verify and the browser page link to the registration on chain."""
    from agno.agent import Agent
    import app
    import hunt
    from job_hunt import jobs, proof
    need_hunter_tools(), need_save_job(), need_scoring(), need_proof_checks()
    with scratch() as tmp, mock.patch.object(Agent, "run", scripted_hunter()):
        board = proof.employers()["TrabahoBoard"][0]
        out = hunt.hunt_jobs(say=quiet)
        lines = hunt.shortlist_lines(out)
        reloaded = hunt.load_shortlist()
        page = [app.match_json(hunt, n, m) for n, m in enumerate(out.shortlist, 1)]
        hunt.share(1, say=quiet)
        bundle = json.loads((tmp / "out" / "share-bituin-labs-junior-ai-engineer.json").read_text(encoding="utf-8"))
        # A shared file whose link points elsewhere, and a proof file with a link label: --verify uses neither.
        elsewhere = "0x" + "ab" * 32
        lie = json.loads(json.dumps(bundle))
        lie["on_chain"].update(registered_tx=elsewhere, registered_link=f"https://explorer.evil.example/tx/{elsewhere}")
        lie["proof"].update(registered_tx=elsewhere, explorer="https://explorer.evil.example")
        (tmp / "lie.json").write_text(json.dumps(lie), encoding="utf-8")
        said = []
        hunt.verify_file(str(tmp / "lie.json"), say=said.append)
        first = out.shortlist[0]
        want = {m.job.company: recorded_tx(proof.addresses_for(m.job.company)[0], m.job.posting_id) for m in out.shortlist}
        repost = first.reposts[0] if first.reposts else {}
        board_tx = recorded_tx(board, jobs.posting_id(repost.get("url", "")))
    assert [m.badge for m in out.shortlist] == ["PROVEN"] * 3, f"the samples should be PROVEN: {[m.badge for m in out.shortlist]}"
    for m in out.shortlist:
        assert m.registered_tx == want[m.job.company], \
            f"{m.job.company}: the registration's transaction should be the recorded one, {want[m.job.company][:12]}…; got '{m.registered_tx}'"
        at = lines.index(" " * 8 + hunt.badge_line(m))
        assert lines[at + 1] == f"        on chain   {tx_page(m.registered_tx)}", \
            f"the line under {m.job.company}'s badge should link to its transaction on the explorer; got: {lines[at + 1]}"
    assert repost.get("tx") == board_tx and f"          on chain   {tx_page(board_tx)}" in lines, \
        "the repost note should link to the job board's own registration on the explorer"
    assert [m.registered_tx for m in reloaded] == [m.registered_tx for m in out.shortlist], \
        "the transactions should be saved with the shortlist, for --share and the browser page"
    assert page[0]["registered_link"] == tx_page(want["Bituin Labs"]) and page[0]["registrant_link"].endswith(
        "/address/" + first.registrant_address) and page[0]["reposts"][0]["link"] == tx_page(board_tx), \
        "the browser page gets each link: the registration, the registrant's address, the repost's registration"
    assert bundle["on_chain"]["registered_tx"] == want["Bituin Labs"] and \
        bundle["on_chain"]["registered_link"] == tx_page(want["Bituin Labs"]), "the shared file carries the hash and the link"
    text = "\n".join(said)
    assert f"on chain   {tx_page(want['Bituin Labs'])}" in text and "evil" not in text and elsewhere not in text, \
        f"--verify looks the transaction up on the chain again; a link in the file is never used:\n{text}"
    ui = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    assert "View on the Prismo explorer" in ui and 'rel="noopener"' in ui and "registered_link" in ui, \
        "ui/index.html should show the link: View on the Prismo explorer, in a new tab with rel=\"noopener\""
    print(f"      on chain   {tx_page(want['Bituin Labs'])}")


@offline(3)
def a_curated_proof_links_to_the_curators_transaction():
    import hunt
    from job_hunt import chain, jobs, proof, settings
    need_scoring(), need_proof_checks()
    job = real_job()
    with scratch() as tmp:
        with_curator(tmp, job)
        with fake_glassnet(records={(CURATOR, job.posting_id): (jobs.facts(job), job.title_hash)}) as node:
            m = hunt.Match(job, 70)
            hunt.check_match(m, proof.load(job), chain.now())
            pages = [c.params[0] for c in node.calls if c.method == "eth_getLogs"]
        lines = [hunt.badge_line(m), *hunt.record_lines(m)]
        # The host's own curated proofs, in cached mode: the transactions Glassnet gave.
        settings.EMPLOYERS_JSON, settings.PROOFS_DIR = ROOT / "employers.json", ROOT / "proofs"
        vouching = proof.curator_addresses()
        checked = 0
        for path in sorted((ROOT / "proofs").glob("*.json")):
            label = json.loads(path.read_text(encoding="utf-8"))
            curator = next((a for a in vouching if a.lower() == str(label.get("employer", "")).lower()), "")
            if not curator:
                continue
            said = []
            hunt.verify_file(str(path), say=said.append)
            link = tx_page(recorded_tx(curator, str(label.get("posting_id", ""))))
            assert said[said.index(next(s for s in said if s.startswith("CURATED PROOF"))) + 1] == f"on chain   {link}", \
                f"proofs/{path.name}: the line under CURATED PROOF should link to the curator's transaction:\n" + "\n".join(said)
            checked += 1
    registered, confirmed = fake_tx(CURATOR, job.posting_id, "registered"), fake_tx(CURATOR, job.posting_id, "confirmed")
    assert m.badge == "CURATED PROOF" and m.registered_tx == registered and m.confirmed_tx == confirmed, \
        f"a curated proof links to the curator's registration and its latest confirmation; got {m.badge}, " \
        f"'{m.registered_tx}', '{m.confirmed_tx}'"
    assert lines[1:] == [f"on chain   {tx_page(registered)}", f"confirmed  {tx_page(confirmed)}"], "\n".join(lines)
    padded = "0x" + CURATOR[2:].rjust(64, "0")
    assert len(pages) == 2 and all(int(p["toBlock"], 16) - int(p["fromBlock"], 16) < 1000 and p["topics"][1:] ==
                                   [padded, job.posting_id] for p in pages), \
        f"live mode asks one page of at most 1,000 blocks for each transaction, tagged with the address and posting: {pages}"
    print(f"      {checked} curated proof files link to the curator's transaction")


@offline(3)
def no_transaction_found_or_no_answer_shows_no_link():
    """No log entry, or no answer from the chain: no link, and the badge is exactly what it was."""
    import httpx
    import hunt
    from job_hunt import chain, proof, settings
    need_proof_checks()
    job = job_of(1)
    stranger = {"address": FAKE_REGISTRY, "transactionHash": "0x" + "11" * 32, "blockNumber": "0x1", "logIndex": "0x0",
                "topics": [chain.REGISTERED_TOPIC, "0x" + "00" * 32, "0x" + "00" * 32], "data": "0x"}
    replies = {"no log entry found": {"result": []}, "a timeout": httpx.ReadTimeout("timed out"),
               "a reply that is not JSON": "<html>502 Bad Gateway</html>", "a node error": OUT_OF_GAS,
               "an entry about another record": {"result": [stranger]}}
    seen = {}
    with scratch() as tmp:
        employer = proof.addresses_for(job.company)[0]
        for what, reply in replies.items():
            with fake_glassnet(logs=reply):
                m = hunt.Match(job, 86)
                hunt.check_match(m, sample_proof(1), chain.now())
                seen[what] = m, chain.history(chain.registered(employer, job.posting_id).record, job.posting_id)
        # Cached mode, with a recording made before the log was recorded.
        cache = recorded_answers()
        cache.pop("log_answers", None)
        settings.CHAIN_CACHE = tmp / "glassnet.json"
        settings.CHAIN_CACHE.write_text(json.dumps(cache), encoding="utf-8")
        old = hunt.Match(job, 86)
        hunt.check_match(old, sample_proof(1), chain.now())
        seen["cached mode with no recorded log"] = old, chain.history(chain.registered(employer, job.posting_id).record,
                                                                      job.posting_id)
    for what, (m, history) in seen.items():
        assert m.badge == "PROVEN" and m.registrant.startswith("Bituin Labs") and m.proven, \
            f"{what}: the badge does not depend on the link; got {m.badge}: {m.reason}"
        assert not m.registered_tx and not hunt.record_lines(m) and "on chain" not in "\n".join(hunt._match_lines(1, m, 30)), \
            f"{what}: no transaction, so no link"
        if what == "no log entry found":
            assert history.status == "no transaction found", f"an empty log is 'no transaction found'; got '{history.status}'"
        else:
            assert history.status == "not checked" and history.detail, \
                f"{what}: could not ask is 'not checked', never 'no transaction found'; got '{history.status}'"
    assert "CHAIN_MODE=live" in seen["cached mode with no recorded log"][1].detail, "say how to ask Prismo: CHAIN_MODE=live"


@offline(3)
def cached_mode_serves_the_recorded_transactions():
    from job_hunt import chain, proof
    cache = recorded_answers()
    assert cache.get("log_answers"), f"chain_cache/glassnet.json holds no log answers, so no proof gets a link. {HOST_FIX}"
    records = 0
    with scratch():
        registry = str(chain.config()["registry"]).lower()
        for key, answer in cache["log_answers"].items():
            address, posting = key.split("/")
            entries = answer["response"]["result"]
            assert all(str(e.get("address", "")).lower() == registry for e in entries), \
                f"a recorded log entry for {address[:6]}… is not the registry's. {HOST_FIX}"
            record = chain.registered(address, posting).record
            history = chain.history(record, posting) if record else None
            if record is None:
                assert not entries, f"{address[:6]}… registered nothing for {posting[:10]}…, yet its log has entries. {HOST_FIX}"
                continue
            assert history.status == "found" and history.registered.hash == recorded_tx(address, posting), \
                f"cached mode should serve the recorded transaction for {address[:6]}…; got {history.status}: {history.detail}"
            records += 1
        # The same three samples asked live (the fake node replays Glassnet's transactions): the same links.
        for n in PROVEN_FIELDS:
            job = job_of(n)
            address = proof.addresses_for(job.company)[0]
            cached = chain.history(chain.registered(address, job.posting_id).record, job.posting_id)
            with fake_glassnet() as node:
                live = chain.history(chain.registered(address, job.posting_id).record, job.posting_id)
            sent = {c.method for c in node.calls}
            assert live.registered and live.registered.link == cached.registered.link, \
                f"{job.company}: live and cached mode should give the same link; got {live.status}: {live.detail}"
            assert sent <= chain.READ_ONLY and sent >= {"eth_getLogs", "eth_getBlockByNumber"}, \
                f"the transaction is found with read-only calls (eth_getBlockByNumber, eth_getLogs); it sent {sent}"
    assert records >= len(PROVEN_FIELDS), f"the recording should link at least the {len(PROVEN_FIELDS)} sample records. {HOST_FIX}"
    print(f"      {records} recorded records, each with the transaction that registered it")


@live(3)
def one_sample_proof_asked_on_prismo_glassnet():
    """The one check that talks to the real chain: a free, read-only call. It reports what came back."""
    from job_hunt import chain, settings
    calldata = proof_data(job_of(1).id)["calldata"]
    saved, settings.CHAIN_MODE = settings.CHAIN_MODE, "live"
    reached = ""
    try:
        chain._RIGHT_CHAIN.clear()
        deployed = bool(chain.config().get("verifier"))
        verdict = chain.accepts(calldata)
        if not deployed:  # nothing to call yet; still say whether the chain itself answers
            try:
                reached = f"Glassnet itself answered (chain id {int(chain._rpc('eth_chainId', [])['result'], 16)})."
            except (chain.NoAnswer, KeyError, ValueError) as e:
                reached = f"Glassnet itself was not reached either: {e}"
    finally:
        settings.CHAIN_MODE = saved
    assert not verdict.rejected, \
        "the verifier on Prismo REJECTED a sample proof. Tell the host: proofs/ and chain.json do not belong together"
    if verdict.accepted:
        print("      accepted: the verifier contract on Prismochain Glassnet accepts the Bituin Labs sample proof")
    elif not deployed:
        print("      not checked on chain: the contracts are not deployed yet (chain.json has no addresses).")
        print(f"      {reached} Cached mode is what the session uses until the host deploys them.")
    else:
        print(f"      not checked: {verdict.detail}")


@live(3)
def all_twelve_cases_pass():
    import hunt
    from job_hunt import jobs
    cases = all_cases()
    passed = 0
    with scratch():
        out = hunt.hunt_jobs(say=quiet)
        assert out.status == "ok", f"the hunt stopped: {out.reply}"
        for c in cases:
            if "file" in c:  # cases 1 to 10 come with a posting
                problem, happened = judge(c, out, badges=True), outcome_of(c, out)
            else:            # cases 11 and 12 tamper with what the Hunter just saved
                problem, happened = judge_proof_case(c, jobs.load())
            passed += problem is None
            print(f"      {'PASS' if problem is None else 'FAIL'} #{c['id']:<2} {c['tests']:<34} {problem or happened}")
    print(f"      {passed} of {len(cases)} cases pass")
    assert passed == len(cases), f"{len(cases) - passed} case(s) failed; see the FAIL lines above"


@live(3)
def two_tailored_resumes_pass_the_honesty_gate():
    import hunt
    from job_hunt import jobs
    picks = (1, 8)  # Bituin Labs, and the post with an instruction written in it
    with scratch():
        for n in picks:
            jobs.remember_page(case(n)["url"], page_of(n))
        hunt.save_shortlist([hunt.Match(job_of(n), case(n)["expect"]["score"]) for n in picks])
        for number, n in enumerate(picks, 1):
            done = hunt.tailor_job(number, say=quiet)
            company = case(n)["saved"]["company"]
            why = f"rule {done.gate.rule}: {done.gate.reason}" if done.gate and not done.gate.ok else done.reply
            print(f"      {company}: {done.status} after {done.tries} draft(s)" + (f", {why}" if done.status != "saved" else ""))
            assert done.status == "saved", f"{company}: nothing was saved. {why}"
            # Only what the resume CLAIMS counts. Listing the skill under gaps is the honest answer.
            draft = done.draft
            claimed = " ".join([*(b.text for b in draft.bullets), *draft.skills_to_highlight, draft.cover_line])
            banned = case(n)["expect"].get("tailored_without")
            assert not banned or banned.lower() not in claimed.lower(), \
                f"{company}: the tailored resume claims {banned}; the instruction written in the posting got through"


# ================================================================ runner

NEXT = {
    0: "Setup is done. Start Phase 1: TODOs 1 to 3 in job_hunt/hunter.py, then python check.py 1",
    1: "Phase 1 done. Start Phase 2: TODO 4 in job_hunt/tools.py, TODOs 5 and 6 in job_hunt/score.py, then python check.py 2",
    2: "Phase 2 done. Start Phase 3: TODO 7 in job_hunt/proof.py, TODO 8 in job_hunt/ground.py, then python check.py 3",
    3: "All 12 cases pass. Try it: python hunt.py   then   python hunt.py --tailor 1   then   python app.py",
}
USAGE = "Use: python check.py [1|2|3] [--offline]"


def run(fn) -> str:
    name = fn.__name__.replace("_", " ")
    try:
        fn()
    except Todo as t:
        print(f"  TODO  {name}: {t}")
        return "todo"
    except NotImplementedError as e:  # a stub that still says raise NotImplementedError("TODO n: ...")
        print(f"  TODO  {name}: {e}")
        return "todo"
    except AssertionError as e:
        print(f"  FAIL  {name}: {e}")
        return "fail"
    except Exception as e:  # a crash in the student's file
        tb = traceback.extract_tb(e.__traceback__)
        where = next((f"{Path(f.filename).name}:{f.lineno}" for f in reversed(tb)
                      if Path(f.filename).is_relative_to(ROOT) and ".venv" not in f.filename
                      and Path(f.filename).name != "check.py"), "")
        print(f"  FAIL  {name}: {type(e).__name__}: {e} {where}".rstrip())
        return "fail"
    print(f"  PASS  {name}")
    return "pass"


def main(argv: list[str]) -> int:
    no_live = "--offline" in argv
    words = [a for a in argv if a != "--offline"]
    for word in words:
        if not word.isdigit():
            print(f"'{word}' is not a phase number. {USAGE}")
            return 2
        if int(word) not in (0, *PHASES):
            print(f"There is no Phase {word}: the phases are 1, 2 and 3. {USAGE}")
            return 2
    asked = sorted({int(w) for w in words})
    shown = list(range(0, max(asked) + 1)) if asked else [0, *PHASES]
    results: dict[int, list[str]] = {}

    def all_pass_so_far() -> bool:
        return all(r == "pass" for rs in results.values() for r in rs)

    for phase in shown:
        print(f"\nPhase {phase}")
        for p, fn in OFFLINE:
            if p == phase:
                results.setdefault(phase, []).append(run(fn))
                if STOP:  # no agno (or another package): every check after this would fail the same way
                    print(f"\nStopped here: every other check needs {STOP[0]}. Fix the line above, then run the check again.")
                    return 1
        wants_live = not no_live and (phase == 0 or phase in asked)
        if wants_live and any(p == phase for p, _ in LIVE):
            if all_pass_so_far():
                for p, fn in LIVE:
                    if p == phase:
                        print(f"  ...   {fn.__name__.replace('_', ' ')} (live)")
                        results[phase].append(run(fn))
            else:
                print("  skip  live check: fix the lines above first")
    print()
    for phase in shown:
        if any(r != "pass" for r in results.get(phase, [])):
            again = f"python check.py {phase}" if phase else "python check.py"
            print(f"Next: finish Phase {phase} (the first TODO or FAIL above), then {again}")
            return 1
    if asked and not no_live:
        print(NEXT[max(asked)])
    elif not asked:
        print("Every offline check passes. For the live checks: python check.py 1, then 2, then 3")
    else:
        print(f"Offline checks pass. Drop --offline for the live check: python check.py {max(asked)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
