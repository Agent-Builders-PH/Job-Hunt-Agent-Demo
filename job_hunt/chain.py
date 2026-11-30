"""Prismochain Glassnet: the two questions the agent asks the chain (Phase 3). You don't need to edit this.

    chain.accepts(calldata)                   does the verifier contract accept this proof?
    chain.registered(employer, posting_id)    what did this address register for this posting?

    CHAIN_MODE=cached  replay the answers saved in chain_cache/glassnet.json (the default; no network)
    CHAIN_MODE=live    ask Glassnet itself: plain JSON-RPC over httpx. No key, no wallet, no cost.

Try it on one proof:  python -m job_hunt.chain proofs/bituin-labs-junior-ai-engineer.json

The idea in plain words. A blockchain node answers questions over HTTPS. Reading is free:
`eth_call` runs a contract's function on the node and returns the answer; nothing is stored, signed
or paid for. Two contracts live on Glassnet, Prismo's public test network:

    the verifier    takes a proof's bytes and says whether the math checks out
    the registry    remembers which address registered which posting's facts, and when

Three answers that must never be mixed up:

    accepted       the verifier returned the word for 1
    rejected       the verifier ran and refused: the node says "execution reverted"
    not checked    anything else: no network, a timeout, another error, no contract at the address

Only "rejected" may remove a job, and only "accepted" may call it proven. "Not checked" is neither:
the question was never answered, so the job is shown as NOT CHECKED.

One more rule lives here. What a proof makes public (the six posting facts, the profile commitment,
the keep bit) is read out of the proof's own bytes by decode(), and from nowhere else. The decoder
is strict: bytes that are not laid out exactly the way the prover writes them are refused, because a
crafted file can show one list of values to a careless reader and another to the contract.
"""
from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from . import settings

ACCEPTED, REJECTED, NOT_CHECKED = "accepted", "rejected", "not checked"
FOUND, NOTHING = "found", "nothing registered"

TIMEOUT_S = 30                   # most answers take a second; one sample call took 19
PHT = timezone(timedelta(hours=8), "PHT")    # Manila time, for the times printed on a badge line


@dataclass
class Verdict:
    """The verifier's answer about one proof."""
    status: str            # accepted | rejected | not checked
    detail: str = ""       # for not checked: what happened, and what to do about it

    @property
    def accepted(self) -> bool:
        return self.status == ACCEPTED

    @property
    def rejected(self) -> bool:
        return self.status == REJECTED

    @property
    def checked(self) -> bool:
        return self.status != NOT_CHECKED


@dataclass
class Record:
    """One registry record: an employer's address saying "these are my posting's facts"."""
    employer: str               # the address that registered it, lower case
    registered_at: datetime     # the block time of the registration (UTC)
    confirmed_at: datetime      # the last time the employer said "still true" (UTC)
    title_hash: str             # sha256 of the normalised job title
    facts: list[int]            # the six posting facts, in jobs.FACT_FIELDS order


@dataclass
class Lookup:
    """The registry's answer to "what did this address register for this posting?"."""
    status: str                 # found | nothing registered | not checked
    record: Record | None = None
    detail: str = ""

    @property
    def checked(self) -> bool:
        return self.status != NOT_CHECKED


class NoAnswer(Exception):
    """The question could not be put, or no usable answer came back. The message carries the fix."""


# --------------------------------------------------------------------------- reading a proof's bytes
# The same strict decoder the host's prover uses. Every word is 32 bytes, big-endian:
#
#     4 bytes   0x1e8e1e13            the function: verifyProof(bytes proof, uint256[] instances)
#     word      0x40                  where the proof starts
#     word      0x60 + proof length   where the public values start
#     word      proof length
#     bytes     the proof
#     word      9                     how many public values
#     9 words   the public values     [0] a hash (unused here), [1] the profile commitment,
#                                     [2..7] the six posting facts, [8] the keep bit
#     word      0                     a trailing word the prover always adds

SELECTOR = bytes.fromhex("1e8e1e13")
WORD = 32
FIELD_MODULUS = 21888242871839275222246405745257275088548364400416034343698204186575808495617
VALUE_LIMIT = 2**28              # the circuit refuses any fact this large
PUBLIC_VALUES = 9


class CalldataError(ValueError):
    """The bytes are not laid out as a proof for this circuit."""


@dataclass
class Public:
    """What a proof makes public. Everything else in it stays hidden."""
    facts: list[int]             # still_open, open_to_ph, setup, shift, pay_listed, pay_top_php_month
    profile_commitment: str      # one number standing for the hidden profile: "0x" + 64 hex digits
    keep: int                    # 1: these facts pass every deal-breaker of that profile; 0: they don't


def as_bytes(calldata: bytes | str) -> bytes:
    if isinstance(calldata, (bytes, bytearray)):
        return bytes(calldata)
    text = str(calldata).strip()
    text = text[2:] if text[:2] in ("0x", "0X") else text
    try:
        return bytes.fromhex(text)
    except ValueError:
        raise CalldataError("The proof is not valid hex.") from None


def decode(calldata: bytes | str) -> Public:
    """A proof's bytes -> the values the verifier contract checks it against. Refuses any other layout."""
    data = as_bytes(calldata)
    if data[:4] != SELECTOR:
        raise CalldataError("The proof does not start with the verifier's function selector.")
    body = data[4:]                                  # the offsets inside count from here
    if len(body) < 5 * WORD or len(body) % WORD:
        raise CalldataError("The proof is too short, or not a whole number of 32-byte words.")

    def word(at: int) -> int:
        if at + WORD > len(body):
            raise CalldataError("The proof ends before a value it points to.")
        return int.from_bytes(body[at: at + WORD], "big")

    proof_offset, values_offset = word(0), word(WORD)
    if proof_offset != 2 * WORD:
        raise CalldataError("The proof bytes do not start where the prover puts them.")
    proof_length = word(proof_offset)
    if proof_length % WORD or proof_length > len(body):
        raise CalldataError("The proof length is not a whole number of words.")
    if values_offset != proof_offset + WORD + proof_length:
        raise CalldataError("The public values do not start right after the proof.")
    count, first = word(values_offset), values_offset + WORD
    if count != PUBLIC_VALUES:
        raise CalldataError(f"Expected {PUBLIC_VALUES} public values, found {count}.")
    # The values, then exactly one trailing zero word, then nothing.
    if len(body) != first + count * WORD + WORD or word(first + count * WORD) != 0:
        raise CalldataError("There are extra or changed bytes after the public values.")
    values = [word(first + i * WORD) for i in range(count)]
    if any(v >= FIELD_MODULUS for v in values):
        raise CalldataError("A public value is too large for the proof system.")
    facts, keep = values[2:8], values[8]
    if keep not in (0, 1) or any(v >= VALUE_LIMIT for v in facts):
        raise CalldataError("A public value is outside what the circuit allows.")
    return Public(facts, "0x" + values[1].to_bytes(WORD, "big").hex(), keep)


# --------------------------------------------------------------------------- chain.json and the recorded answers

def config() -> dict:
    """chain.json: the chain's id and address, the two contract addresses, the pinned profile commitment."""
    return json.loads(settings.CHAIN_JSON.read_text(encoding="utf-8"))


def pinned_commitment() -> str:
    """The one profile the community's proofs are about. A proof about any other profile is not accepted."""
    return str(config().get("profile_commitment") or "").lower()


def live() -> bool:
    return settings.CHAIN_MODE == "live"


def recorded() -> dict:
    """chain_cache/glassnet.json: what Glassnet answered when the host recorded the samples."""
    if not settings.CHAIN_CACHE.exists():
        raise NoAnswer("The recorded answers are missing (chain_cache/glassnet.json). Get the repo's "
                       "chain_cache/ folder back, or set CHAIN_MODE=live in .env to ask Prismo.")
    return json.loads(settings.CHAIN_CACHE.read_text(encoding="utf-8"))


def now() -> datetime:
    """The moment freshness is judged at.

    Live mode uses the clock. Cached mode uses the moment the answers were recorded: a recording
    is a snapshot, and a record that was fresh in it stays fresh however old the snapshot gets.
    """
    if not live():
        try:
            return datetime.fromisoformat(recorded()["recorded_at"].replace("Z", "+00:00"))
        except (NoAnswer, KeyError, ValueError):
            pass
    return datetime.now(timezone.utc)


def when(moment: datetime) -> str:
    """'Dec 3 2:02 PM': a chain time in Manila time, the same on every laptop."""
    local = moment.astimezone(PHT)
    return f"{local:%b} {local.day} {local.hour % 12 or 12}:{local:%M} {'AM' if local.hour < 12 else 'PM'}"


def route() -> str:
    """Where this run's answers come from, in words, for step 4's first line."""
    if live():
        return "live on Prismo Glassnet"
    return "with recorded answers from Prismo Glassnet"


def route_note() -> str:
    """One more line for cached mode: when the answers were recorded, and what is simulated in them."""
    if live():
        return ""
    try:
        cache = recorded()
    except NoAnswer as e:
        return str(e)
    note = f"recorded {when(now())} Manila time"
    if cache.get("route") != "deployed":
        note += "; the contracts are not deployed yet, so who registered and when are simulated"
    return note


# --------------------------------------------------------------------------- asking: live or recorded

def client() -> httpx.Client:
    """The HTTP client live mode uses. check.py swaps a fake in here, so no check touches the network."""
    return httpx.Client(timeout=TIMEOUT_S)


def rpc_url() -> str:
    return settings.GLASSNET_RPC_URL or config()["rpc"]


def _rpc(method: str, params: list) -> dict:
    """One JSON-RPC request to Glassnet. Returns the reply as a dict, or raises NoAnswer."""
    url = rpc_url()
    try:
        with client() as http:
            response = http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    except httpx.TimeoutException:
        raise NoAnswer(f"Prismo did not answer within {TIMEOUT_S} seconds. Run it again, or set CHAIN_MODE=cached.") from None
    except httpx.HTTPError as e:
        raise NoAnswer(f"Can't reach Prismo at {url} ({type(e).__name__}). Check your internet connection, "
                       "or set CHAIN_MODE=cached.") from None
    try:
        reply = response.json()
    except ValueError:
        reply = None
    if not isinstance(reply, dict) or ("result" not in reply and "error" not in reply):
        raise NoAnswer(f"Prismo's reply was not an answer (HTTP {response.status_code}). Run it again, "
                       "or set CHAIN_MODE=cached.")
    return reply


_RIGHT_CHAIN: set[str] = set()      # the RPC addresses already seen to be Glassnet in this run


def _ask_live(contract: str, data: str) -> dict:
    address = config().get(contract)
    if not address:
        raise NoAnswer("The contracts are not deployed on Prismo yet (chain.json has no addresses). "
                       "Set CHAIN_MODE=cached in .env to use the recorded answers.")
    if rpc_url() not in _RIGHT_CHAIN:
        reply = _rpc("eth_chainId", [])
        try:
            found = int(str(reply.get("result")), 16)
        except ValueError:
            found = None
        if found != config()["chain_id"]:
            raise NoAnswer(f"GLASSNET_RPC_URL in .env does not lead to Prismochain Glassnet (chain id {found}, "
                           f"expected {config()['chain_id']}). Copy the line from .env.example.")
        _RIGHT_CHAIN.add(rpc_url())
    return _rpc("eth_call", [{"to": address, "data": data}, "latest"])


def _ask_recorded(kind: str, key: str, what: str) -> dict:
    answer = recorded().get(kind, {}).get(key)
    if answer is None:
        raise NoAnswer(f"There is no recorded answer for {what}. Set CHAIN_MODE=live in .env to ask Prismo.")
    return answer["response"]


def _error_text(reply: dict) -> str:
    error = reply.get("error")
    return str(error.get("message", "")) if isinstance(error, dict) else str(error or "")


# --------------------------------------------------------------------------- question 1: the verifier

TRUE_WORD = "0x" + "00" * 31 + "01"


def accepts(calldata: bytes | str) -> Verdict:
    """Does the verifier contract accept exactly these bytes? Accepted, rejected or not checked."""
    try:
        data = as_bytes(calldata)
    except CalldataError as e:
        return Verdict(NOT_CHECKED, str(e))
    try:
        if live():
            reply = _ask_live("verifier", "0x" + data.hex())
        else:
            reply = _ask_recorded("verifier_answers", hashlib.sha256(data).hexdigest(),
                                  "this exact proof: the file is new, or it was edited")
    except NoAnswer as e:
        return Verdict(NOT_CHECKED, str(e))
    return read_verdict(reply)


def read_verdict(reply: dict) -> Verdict:
    """One JSON-RPC reply to the verify call -> a Verdict. Live and recorded answers both pass through here."""
    result = reply.get("result")
    if isinstance(result, str) and result.lower() == TRUE_WORD:
        return Verdict(ACCEPTED)
    # The verifier never answers "false": it returns 1 or it reverts. A revert is the only rejection.
    if reply.get("error") is not None and _error_text(reply).startswith("execution reverted"):
        return Verdict(REJECTED)
    if result == "0x":
        return Verdict(NOT_CHECKED, "There is no contract at the verifier address in chain.json, so nothing "
                                    "checked the proof. Get the repo's chain.json back.")
    if reply.get("error") is not None:
        return Verdict(NOT_CHECKED, f"Prismo could not run the check ({_error_text(reply)[:120]}). Run it again, "
                                    "or set CHAIN_MODE=cached.")
    return Verdict(NOT_CHECKED, "Prismo's reply was neither 'accepted' nor a rejection. Run it again, "
                                "or set CHAIN_MODE=cached.")


# --------------------------------------------------------------------------- question 2: the registry

GET_SELECTOR = "7b82d74e"           # the registry's function: get(address employer, bytes32 postingId)
RECORD_WORDS = 10                   # employer, registeredAt, confirmedAt, titleHash, then the six facts


def _hex(value: str, digits: int, what: str) -> str:
    text = str(value).strip().lower()
    text = text[2:] if text.startswith("0x") else text
    if len(text) != digits or any(c not in "0123456789abcdef" for c in text):
        raise NoAnswer(f"{value} is not {what} (0x and {digits} hex digits).")
    return text


def registered(employer: str, posting_id: str) -> Lookup:
    """What did this address register for this posting? Found, nothing registered, or not checked."""
    try:
        address = _hex(employer, 40, "a chain address; fix it in employers.json")
        posting = _hex(posting_id, 64, "a posting id")
        if live():
            reply = _ask_live("registry", "0x" + GET_SELECTOR + address.rjust(64, "0") + posting)
        else:
            reply = _ask_recorded("registry_answers", f"0x{address}/0x{posting}",
                                  f"what 0x{address[:4]}…{address[-4:]} registered for this posting")
    except NoAnswer as e:
        return Lookup(NOT_CHECKED, detail=str(e))
    return read_record(reply, address)


def read_record(reply: dict, address: str) -> Lookup:
    """One JSON-RPC reply to the registry call -> a Lookup. `address` is who was asked about."""
    result = reply.get("result")
    if result == "0x":
        return Lookup(NOT_CHECKED, detail="There is no contract at the registry address in chain.json. "
                                          "Get the repo's chain.json back.")
    if not isinstance(result, str) or len(result) != 2 + RECORD_WORDS * 64:
        why = _error_text(reply)[:120] or "an answer of the wrong size"
        return Lookup(NOT_CHECKED, detail=f"Prismo could not read the registry ({why}). Run it again, "
                                          "or set CHAIN_MODE=cached.")
    words = [int(result[2 + i * 64: 66 + i * 64], 16) for i in range(RECORD_WORDS)]
    if not any(words):
        return Lookup(NOTHING)           # ten zero words: this address never registered this posting
    if f"{words[0]:040x}" != address.lower().removeprefix("0x"):   # addresses compare without their capitals
        return Lookup(NOT_CHECKED, detail="The registry answered about another address than the one asked for.")
    stamp = lambda seconds: datetime.fromtimestamp(seconds, timezone.utc)
    return Lookup(FOUND, Record("0x" + f"{words[0]:040x}", stamp(words[1]), stamp(words[2]),
                                "0x" + f"{words[3]:064x}", words[4:10]))


# --------------------------------------------------------------------------- try it

if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2:
        sys.exit("usage: python -m job_hunt.chain proofs/<job id>.json")
    with open(sys.argv[1], encoding="utf-8") as f:
        proof_bytes = json.load(f)["calldata"]
    public = decode(proof_bytes)
    print(f"[{settings.CHAIN_MODE}] the proof makes public:")
    print(f"  facts               {public.facts}")
    print(f"  profile commitment  {public.profile_commitment}")
    print(f"  keep                {public.keep}")
    verdict = accepts(proof_bytes)
    print(f"the verifier says: {verdict.status}" + (f" ({verdict.detail})" if verdict.detail else ""))
