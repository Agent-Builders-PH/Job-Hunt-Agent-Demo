"""Prismochain Glassnet: the two questions the agent asks the chain (Phase 3). You don't need to edit this.

    chain.accepts(calldata)                   does the verifier contract accept this proof?
    chain.registered(employer, posting_id)    what did this address register for this posting?
    chain.history(record, posting_id)         and in which transaction? (a link for the explorer)

    CHAIN_MODE=cached  replay the answers saved in chain_cache/glassnet.json (the default; no network)
    CHAIN_MODE=live    ask Glassnet itself: plain JSON-RPC over httpx. No key, no wallet, no cost.

Only reading methods are ever sent (READ_ONLY below). Nothing is signed, nothing is paid for.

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
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from . import settings

ACCEPTED, REJECTED, NOT_CHECKED = "accepted", "rejected", "not checked"
FOUND, NOTHING = "found", "nothing registered"
NO_TRANSACTION = "no transaction found"

# The only JSON-RPC methods this file may send. Each one reads; none signs, sends or pays.
READ_ONLY = frozenset({"eth_chainId", "eth_blockNumber", "eth_call", "eth_getBlockByNumber", "eth_getLogs"})
ASKS = 4                         # a node that is still syncing gives empty answers: ask again, at most this often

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


@dataclass
class Tx:
    """One transaction on chain: its hash and the block it is in."""
    hash: str                   # "0x" + 64 hex digits, lower case
    block: int

    @property
    def link(self) -> str:
        return tx_link(self.hash)


@dataclass
class History:
    """The answer to "in which transactions was this record written?", read from the registry's own log."""
    status: str                 # found | no transaction found | not checked
    registered: Tx | None = None    # the register() that wrote the record as it stands
    confirmed: Tx | None = None     # the latest confirm() after it; None when there is none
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
    if method not in READ_ONLY:
        raise PermissionError(f"{method} is not a reading method, and this agent only reads the chain.")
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
_PINNED: dict[str, str] = {}        # RPC address -> the block every live read of this run is made at


def _known_block() -> int:
    """The newest block this repo already knows holds every record: the recording's, or the deploy's."""
    try:
        seen = int(recorded().get("block") or 0)
    except (NoAnswer, ValueError, TypeError, OSError):
        seen = 0
    deployed = [int(d.get("block") or 0) for d in (config().get("deployed") or {}).values() if isinstance(d, dict)]
    return max([seen, *deployed])


def _pinned_block() -> str:
    """The block every live read of this run is pinned to, as hex.

    Glassnet's RPC address can lead to more than one node, and a node that is still syncing
    answers from an old state: no contract yet, or a record not registered yet. So this run asks
    for the newest block a few times, keeps the highest, refuses one older than what the repo
    already knows, and reads every answer at that block. A node that doesn't have the block
    answers with an error, which is asked again; it never answers from its old state.
    """
    url = rpc_url()
    if url not in _PINNED:
        newest = 0
        for _ in range(3):
            try:
                newest = max(newest, int(str(_rpc("eth_blockNumber", []).get("result")), 16))
            except (NoAnswer, ValueError):
                continue
        if newest < max(_known_block(), 1):
            raise NoAnswer("Prismo's node is still catching up (it is behind blocks this repo already knows). "
                           "Run it again in a minute, or set CHAIN_MODE=cached.")
        _PINNED[url] = hex(newest)
    return _PINNED[url]


def _settled(reply: dict) -> bool:
    """Is this eth_call reply a real answer, rather than a node that couldn't answer yet?"""
    result = reply.get("result")
    if isinstance(result, str) and result not in ("", "0x"):
        return True
    return _error_text(reply).startswith("execution reverted")    # the verifier's "no": a real answer


def _ask_live(contract: str, data: str) -> dict:
    address = _deployed(contract)
    block = _pinned_block()
    reply: dict = {}
    for _ in range(ASKS):
        reply = _rpc("eth_call", [{"to": address, "data": data}, block])
        if _settled(reply):
            break
    return reply


def _deployed(contract: str) -> str:
    """The contract's address from chain.json, once the RPC address is known to lead to Glassnet."""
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
    return str(address)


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


# --------------------------------------------------------------------------- question 3: which transaction?
# The registry keeps only the latest state of a record. Every register() and confirm() also writes an
# entry in the chain's log (an "event"), tagged with the employer and the posting id:
#
#     Registered(address indexed employer, bytes32 indexed postingId, bytes32 titleHash, uint256[6] facts)
#     Confirmed(address indexed employer, bytes32 indexed postingId, uint64 confirmedAt)
#
# eth_getLogs asks for the entries with those tags, and each entry names the transaction that wrote
# it. That hash is what the explorer link shows. It comes from the chain (or the recorded answers),
# never from a proof file: a label in a file could point anywhere.
#
# Glassnet answers eth_getLogs for at most 1,000 blocks at a time, and it makes a block every 3
# seconds or so. Paging from the registry's first block would take longer every day. So live mode
# pages straight to the right place: the record already says when it was registered (registeredAt is
# the block time of that transaction), and a few eth_getBlockByNumber calls find the 1,000 blocks
# around that time. Then one eth_getLogs page holds the entry, the same again for the latest confirm.

REGISTERED_TOPIC = "0x2366ea1362e04600b397bfdc84c5038ae355461eaa94c98b80a4b4c3416ff41f"  # keccak256 of the event's signature
CONFIRMED_TOPIC = "0x6284c19c4452aa395e3d996574823d118dc5edc19e1f326f47bb83725e3860d4"
LOG_RANGE = 1000                    # the most blocks Glassnet lists in one eth_getLogs
TRIES = 3                           # a node that is still catching up answers "no such block": ask again
_BLOCK_TIMES: dict[tuple[str, int], int] = {}       # (RPC address, block number) -> its time: blocks never change
_LATEST: dict[str, tuple[float, int, int]] = {}     # RPC address -> (when asked, newest block, its time)


def tx_link(tx_hash: str) -> str:
    """The explorer page of one transaction, or '' when the hash is not one (0x and 64 hex digits)."""
    try:
        return f"{explorer()}/tx/0x{_hex(tx_hash, 64, 'a transaction hash')}" if explorer() else ""
    except NoAnswer:
        return ""


def address_link(address: str) -> str:
    """The explorer page of one address, or '' when it is not an address."""
    try:
        return f"{explorer()}/address/0x{_hex(address, 40, 'an address')}" if explorer() else ""
    except NoAnswer:
        return ""


def explorer() -> str:
    """chain.json's explorer, e.g. https://explorer.glassnet.prismo.network, or '' without one."""
    try:
        url = str(config().get("explorer") or "").rstrip("/")
    except (OSError, ValueError):
        return ""
    return url if url.startswith("https://") else ""


def history(record: Record, posting_id: str) -> History:
    """In which transactions was this record written? Found, no transaction found, or not checked.

    `record` is what chain.registered() found; live mode uses its two times to know where to look.
    """
    try:
        address = _hex(record.employer, 40, "a chain address")
        posting = _hex(posting_id, 64, "a posting id")
        if live():
            reply = _logs_live(address, posting, record)
        else:
            reply = _ask_recorded("log_answers", f"0x{address}/0x{posting}",
                                  f"the transaction behind 0x{address[:4]}…{address[-4:]}'s record for this posting")
    except NoAnswer as e:
        return History(NOT_CHECKED, detail=str(e))
    return read_history(reply, address, posting)


def read_history(reply: dict, address: str, posting: str) -> History:
    """One JSON-RPC reply to eth_getLogs -> a History. Live and recorded answers both pass through here."""
    result = reply.get("result")
    if not isinstance(result, list):
        why = _error_text(reply)[:120] or "an answer that is not a list of log entries"
        return History(NOT_CHECKED, detail=f"Prismo could not list the registry's log ({why}). Run it again, "
                                           "or set CHAIN_MODE=cached.")
    registry = str(config().get("registry") or "").lower()
    tags = ["0x" + address.lower().removeprefix("0x").rjust(64, "0"), "0x" + posting.lower().removeprefix("0x")]
    entries = []
    for entry in result:
        if not isinstance(entry, dict):
            return History(NOT_CHECKED, detail="Prismo's log answer is not a list of log entries.")
        if entry.get("removed") is True:          # undone by a chain reorganisation: it never happened
            continue
        topics = [str(t).lower() for t in entry.get("topics") or []]
        if str(entry.get("address", "")).lower() != registry or len(topics) != 3 or topics[1:] != tags \
                or topics[0] not in (REGISTERED_TOPIC, CONFIRMED_TOPIC):
            return History(NOT_CHECKED, detail="The registry's log answered about another record than the one asked for.")
        try:
            tx = Tx("0x" + _hex(entry.get("transactionHash", ""), 64, "a transaction hash"),
                    int(str(entry.get("blockNumber")), 16))
            at = (tx.block, int(str(entry.get("logIndex", "0x0")), 16))
        except (NoAnswer, ValueError):
            return History(NOT_CHECKED, detail="A log entry from Prismo has no usable transaction hash or block.")
        entries.append((at, topics[0], tx))
    registrations = sorted(e for e in entries if e[1] == REGISTERED_TOPIC)
    if not registrations:
        return History(NO_TRANSACTION)
    latest = registrations[-1]        # register() again overwrites the record: the latest one wrote it
    confirmations = sorted(e for e in entries if e[1] == CONFIRMED_TOPIC and e[0] > latest[0])
    return History(FOUND, latest[2], confirmations[-1][2] if confirmations else None)


def _logs_live(address: str, posting: str, record: Record) -> dict:
    """Live mode: the log entries of one record, from the pages its two times point at."""
    registry = _deployed("registry")
    tags = ["0x" + address.rjust(64, "0"), "0x" + posting]
    entries = _page(registry, [REGISTERED_TOPIC, *tags], int(record.registered_at.timestamp()))
    if record.confirmed_at > record.registered_at:      # equal: never confirmed since it was registered
        entries += _page(registry, [CONFIRMED_TOPIC, *tags], int(record.confirmed_at.timestamp()))
    return {"result": entries}


def _page(registry: str, topics: list[str], at: int) -> list:
    """The log entries with these tags in the 1,000 blocks around the moment `at` (a block time)."""
    first, last = _window(at)
    for attempt in range(TRIES):
        reply = _rpc("eth_getLogs", [{"address": registry, "fromBlock": hex(first), "toBlock": hex(last),
                                      "topics": topics}])
        result = reply.get("result")
        if not isinstance(result, list):
            raise NoAnswer(f"Prismo could not list the registry's log ({_error_text(reply)[:120] or 'no list'}). "
                           "Run it again, or set CHAIN_MODE=cached.")
        if result:
            return result
        # An empty page, where the record's own time says an entry is: a node still catching up answers
        # like that, so ask again. Asked TRIES times and still empty, the answer is "no transaction found".
    return []


def _window(at: int) -> tuple[int, int]:
    """The first and last block of a page (at most LOG_RANGE blocks) that holds every block made at `at`.

    Block times only go up, so this is a search on a sorted list: guess where `at` falls between two
    blocks whose times are known, ask that block's time, keep the half that holds `at`, repeat.
    """
    low = int(((config().get("deployed") or {}).get("registry") or {}).get("block") or 0)
    low_time = _block_time(low)
    high, high_time = _newest(at)
    if not low_time <= at <= high_time:
        raise NoAnswer("The record's time is outside the blocks Prismo has, so its transaction can't be "
                       "looked up. Run it again, or set CHAIN_MODE=cached.")
    for step in range(64):
        if high - low < LOG_RANGE:
            return low, high
        guess = (low + high) // 2 if step % 3 == 2 else \
            low + (at - low_time) * (high - low) // max(high_time - low_time, 1)   # blocks come at a steady pace
        guess = min(max(guess, low + 1), high - 1)
        guess_time = _block_time(guess)
        if guess_time < at:
            low, low_time = guess, guess_time
        elif guess_time > at:
            high, high_time = guess, guess_time
        else:                         # made at that very second: the page goes around it
            return max(low, guess - LOG_RANGE // 2 + 1), min(high, guess + LOG_RANGE // 2)
    raise NoAnswer("Prismo's block times did not lead to the record's transaction. Run it again.")


def _newest(at: int) -> tuple[int, int]:
    """The newest block and its time. Asked again once a minute, or when `at` is newer than what is known."""
    known = _LATEST.get(rpc_url())
    if known and time.monotonic() - known[0] < 60 and at <= known[2]:
        return known[1], known[2]
    for attempt in range(TRIES):
        block = _block("latest")
        number, stamp = int(str(block.get("number")), 16), int(str(block.get("timestamp")), 16)
        if stamp >= at:               # a node that is behind has no block that new yet: ask again
            break
    _LATEST[rpc_url()] = (time.monotonic(), number, stamp)
    return number, stamp


def _block_time(number: int) -> int:
    key = (rpc_url(), number)
    if key not in _BLOCK_TIMES:
        _BLOCK_TIMES[key] = int(str(_block(hex(number)).get("timestamp")), 16)
    return _BLOCK_TIMES[key]


def _block(which: str) -> dict:
    """eth_getBlockByNumber, without the transactions. A node still catching up has no such block: ask again."""
    for attempt in range(TRIES):
        reply = _rpc("eth_getBlockByNumber", [which, False])
        block = reply.get("result")
        if isinstance(block, dict) and "number" in block and "timestamp" in block:
            try:
                int(str(block["number"]), 16), int(str(block["timestamp"]), 16)
                return block
            except ValueError:
                break
        if reply.get("error") is not None:
            break
    raise NoAnswer(f"Prismo did not give block {which} ({_error_text(reply)[:80] or 'no such block'}). "
                   "Run it again, or set CHAIN_MODE=cached.")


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
