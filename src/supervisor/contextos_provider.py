"""Optional ContextOS retrieval for the ContextBuilder: ContextOS ranks, Orchid verifies.

``ContextOSProvider.fetch`` asks the ``contextos`` CLI for a deterministic context pack pinned to the task's
``base_sha`` (``contextos pack``, schema ``contextos.pack/v1``) and then re-checks **every** claim in the packet
itself, in Python, against the task's pinned checkout or mirror, using Git objects only:

* the packet bytes are the canonical JSON serialisation and its ``digest`` matches its body;
* the schema is closed (unknown fields, wrong types and duplicate keys are rejected) and the echoed request,
  project, commit and index agree with what Orchid asked for;
* each item's path is a regular file at ``base_sha`` whose blob id is the item's ``blob``, the blob bytes hash to
  that id and to ``fileSha256``, the byte range lies in the blob on line boundaries with matching line numbers,
  ``chunkHash`` is the SHA-256 of the range bytes and ``content`` equals those bytes exactly;
* ranks are the item positions and no chunk or range appears twice.

It fails closed: any mismatch, schema error, timeout, missing binary or non-zero exit gives *no* ContextOS
context and an explicit diagnostic (``ProviderResult.diagnostic``); unverified content is never returned.
Nothing here widens what a worker may touch: retrieved ranges are supplementary read-only context, and the
mandatory task fields stay Orchid-owned. ContextOS ``budget.used`` is a token count (o200k_base) that needs ContextOS's
tokenizer, so the Python checks bound it by ``budget.tokens`` only; set ``cli_verify`` to also run
``contextos pack verify`` for the exact recount.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from policy.context_provider import MAX_TOKEN_BUDGET, MIN_TOKEN_BUDGET, ContextProviderSettings

REQUEST_SCHEMA = "contextos.pack.request/v1"
PACKET_SCHEMA = "contextos.pack/v1"
ROLES = ("implement", "review", "debug", "test", "explore")
TOKENIZER = "gpt-tokenizer/o200k_base"
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
MAX_QUERY_CHARS = 20000
GIT_TIMEOUT_SECONDS = 30.0
_DEFAULT_PORTS = {"22", "80", "443", "9418"}

_OID = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.-]+)?$")

# Fixed, value-free texts: a diagnostic must be byte-stable for the same failure.
REASONS = {
    "config_invalid": "ContextOS provider is enabled but its configuration cannot produce a request",
    "binary_missing": "the contextos binary was not found or is not executable",
    "timeout": "contextos pack did not finish within the configured timeout",
    "process_error": "contextos pack could not be run",
    "nonzero_exit": "contextos pack exited with a non-zero status",
    "output_too_large": "contextos pack output exceeded the size limit",
    "output_not_json": "contextos pack output is not valid JSON",
    "not_canonical": "the packet bytes are not its canonical JSON serialisation",
    "schema": "the packet does not satisfy contextos.pack/v1",
    "request_mismatch": "the packet does not answer the request Orchid sent",
    "digest": "the packet digest does not match its body",
    "commit_unavailable": "the pinned commit is not available in the task checkout",
    "path": "an item path is not a regular file at the pinned commit",
    "blob": "an item blob id does not match the pinned tree or its bytes",
    "file_sha256": "an item fileSha256 does not match the blob bytes",
    "range": "an item byte range or line numbers do not match the blob",
    "chunk_hash": "an item chunkHash does not match the range bytes",
    "content": "an item content is not the blob bytes of its range",
    "duplicate": "the packet repeats a chunk or range",
    "rank": "item ranks are not the item positions",
    "budget": "the packet budget accounting is inconsistent",
    "knowledge_unverifiable": "the packet carries facts or links that cannot be verified offline",
    "cli_verify_failed": "contextos pack verify rejected the packet",
    "impact_truncated": "contextos impact result was truncated (result, depth or pagination limit)",
    "impact_warnings": "contextos impact reported coverage or index warnings",
    "coverage_unknown": "contextos impact did not report index coverage",
    "coverage_partial": "contextos impact reported partial or incomplete coverage",
    "unknown_repos": "contextos impact reported repositories with unknown coverage",
    "no_index_data": "contextos impact has no index data for one or more repositories",
    "unindexed_changed_file": "one or more changed files have no indexed chunks in ContextOS",
    "unverified_impact_item": "contextos impact returned a stale or proposed link",
}


class ContextProviderFailure(Exception):
    """A fail-closed rejection. ``code`` is a key of ``REASONS``; ``detail`` locates the problem."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class VerifiedItem:
    """One packet item that passed every check. ``content`` is None for reference (``ref``) items."""

    path: str
    blob: str
    file_sha256: str
    chunk_hash: str
    start_byte: int
    end_byte: int
    start_line: int
    end_line: int
    rank: int
    tier: str
    symbol: str | None
    content: str | None
    content_sha256: str | None


@dataclass(frozen=True)
class ProviderResult:
    """Verified items (empty on failure) plus a deterministic diagnostic describing the outcome."""

    items: tuple[VerifiedItem, ...]
    diagnostic: dict[str, Any]

    @property
    def ok(self) -> bool:
        return self.diagnostic.get("status") == "ok"


@dataclass(frozen=True)
class ImpactedEntry:
    """One impacted consumer returned by ``contextos impact --json``."""

    file: str
    symbol: str | None = None
    relation: str = ""
    confidence: str = ""
    status: str = "verified"


@dataclass(frozen=True)
class ImpactQueryResult:
    """Outcome of a ContextOS impact query: ``ok``, ``partial``, ``unavailable``, or ``disabled``."""

    status: str
    impacted: tuple[ImpactedEntry, ...]
    diagnostic: dict[str, Any]
    indexed_files: frozenset[str] = frozenset()

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def canonical_json(value: Any) -> str:
    """ContextOS canonical JSON: sorted keys, no whitespace, UTF-8 (no ASCII escaping)."""

    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def project_identity(task: Mapping[str, Any], settings: ContextProviderSettings) -> str:
    """The ContextOS project the request names: configured verbatim, else ``remote:v1:<host>/<path>`` from a remote URL."""

    if settings.project:
        return settings.project
    url = settings.remote_url or task.get("repo_url")
    if not isinstance(url, str) or not url.strip():
        raise ContextProviderFailure("config_invalid", "no project, remote_url or task repo_url")
    raw = url.strip()
    try:
        scp = re.fullmatch(r"(?:[^@/\s]+@)?(?P<host>[^:/\s]+):(?P<path>(?!//).+)", raw) if "://" not in raw else None
        if scp:
            host, port, path = scp["host"], None, scp["path"]
        else:
            parts = urlsplit(raw)
            if parts.scheme not in {"https", "http", "ssh", "git"}:
                raise ValueError("unsupported scheme")
            host, port, path = parts.hostname or "", parts.port, parts.path
    except ValueError as error:
        raise ContextProviderFailure("config_invalid", f"remote URL not usable: {error}") from None
    host = host.lower()
    segments = [segment for segment in path.split("/") if segment]
    if segments and segments[-1].endswith(".git"):
        segments[-1] = segments[-1][: -len(".git")]
    if not host or not segments or any(segment in {".", ".."} or not segment for segment in segments):
        raise ContextProviderFailure("config_invalid", "remote URL has no usable host or path")
    authority = host if port is None or str(port) in _DEFAULT_PORTS else f"{host}:{port}"
    return f"remote:v1:{authority}/{'/'.join(segments)}"


def task_query(task: Mapping[str, Any]) -> str:
    """The retrieval query: the task's objective and requirements, bounded."""

    parts = [str(task.get("objective", "")).strip()]
    requirements = task.get("requirements")
    if isinstance(requirements, str):
        parts.append(requirements.strip())
    elif isinstance(requirements, Sequence):
        parts.extend(str(item).strip() for item in requirements)
    return "\n".join(part for part in parts if part)[:MAX_QUERY_CHARS]


def build_request(task: Mapping[str, Any], settings: ContextProviderSettings, *, role: str) -> dict[str, Any]:
    base_sha = str(task.get("base_sha", ""))
    if not _OID.fullmatch(base_sha):
        raise ContextProviderFailure("config_invalid", "task base_sha is not a full object id")
    if role not in ROLES:
        raise ContextProviderFailure("config_invalid", f"role {role!r} is not a ContextOS role")
    query = task_query(task)
    if not query:
        raise ContextProviderFailure("config_invalid", "the task has no objective text to query with")
    return {
        "schema": REQUEST_SCHEMA,
        "project": project_identity(task, settings),
        "commit": base_sha,
        "query": query,
        "role": role,
        "budget": {"tokens": settings.token_budget},
        "include": {"facts": False, "links": False, "content": True},
    }


# --- the closed schema (contracts/context-pack.v1.json), enforced without third-party packages ---------------


def _fail(detail: str) -> ContextProviderFailure:
    return ContextProviderFailure("schema", detail)


def _is_int(value: Any, minimum: int | None = None, maximum: int | None = None) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return (minimum is None or value >= minimum) and (maximum is None or value <= maximum)


def _object(value: Any, where: str, required: set[str], optional: set[str] = frozenset()) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(f"{where} must be an object")
    missing = required - set(value)
    extra = set(value) - required - optional
    if missing:
        raise _fail(f"{where} is missing {sorted(missing)}")
    if extra:
        raise _fail(f"{where} has unknown fields {sorted(extra)}")
    return value


def _string(value: Any, where: str, *, pattern: re.Pattern[str] | None = None, max_length: int | None = None, min_length: int = 0) -> str:
    if not isinstance(value, str) or len(value) < min_length or (max_length is not None and len(value) > max_length):
        raise _fail(f"{where} must be a string")
    if pattern is not None and not pattern.fullmatch(value):
        raise _fail(f"{where} has an invalid format")
    return value


def _valid_path(path: str) -> bool:
    return (
        0 < len(path) <= 1024
        and "\x00" not in path
        and "\\" not in path
        and not path.startswith("/")
        and "//" not in path
        and path != "."
        and not any(segment in ("", ".", "..") for segment in path.split("/"))
    )


def _check_request(value: Any, where: str) -> dict[str, Any]:
    request = _object(value, where, {"schema", "project", "commit", "query", "role", "budget", "include"})
    if request["schema"] != REQUEST_SCHEMA:
        raise _fail(f"{where}.schema is not {REQUEST_SCHEMA}")
    _string(request["project"], f"{where}.project", max_length=512, min_length=1)
    _string(request["commit"], f"{where}.commit", pattern=_OID)
    _string(request["query"], f"{where}.query", max_length=MAX_QUERY_CHARS, min_length=1)
    if request["role"] not in ROLES:
        raise _fail(f"{where}.role is not a ContextOS role")
    budget = _object(request["budget"], f"{where}.budget", {"tokens"})
    if not _is_int(budget["tokens"], MIN_TOKEN_BUDGET, MAX_TOKEN_BUDGET):
        raise _fail(f"{where}.budget.tokens is out of range")
    include = _object(request["include"], f"{where}.include", {"facts", "links", "content"})
    if not all(isinstance(flag, bool) for flag in include.values()):
        raise _fail(f"{where}.include flags must be booleans")
    return request


def validate_packet_schema(packet: Any) -> dict[str, Any]:
    """Raise ``ContextProviderFailure('schema')`` unless ``packet`` is a closed, well-typed ``contextos.pack/v1``."""

    document = _object(
        packet, "packet",
        {"schema", "request", "project", "engine", "index", "budget", "items", "knowledge", "omitted", "digest"},
    )
    if document["schema"] != PACKET_SCHEMA:
        raise _fail(f"packet.schema is not {PACKET_SCHEMA}")
    _check_request(document["request"], "packet.request")
    project = _object(document["project"], "packet.project", {"identity", "commit"})
    _string(project["identity"], "packet.project.identity", max_length=512, min_length=1)
    _string(project["commit"], "packet.project.commit", pattern=_OID)
    engine = _object(document["engine"], "packet.engine", {"contextos", "ranker", "chunker", "tokenizer"})
    _string(engine["contextos"], "packet.engine.contextos", pattern=_VERSION)
    if not _is_int(engine["ranker"], 1) or not _is_int(engine["chunker"], 1):
        raise _fail("packet.engine ranker and chunker must be integers >= 1")
    if engine["tokenizer"] != TOKENIZER:
        raise _fail(f"packet.engine.tokenizer must be {TOKENIZER}")
    index = document["index"]
    if isinstance(index, dict) and index.get("mode") == "commit":
        _object(index, "packet.index", {"mode", "commit", "indexer"})
        _string(index["commit"], "packet.index.commit", pattern=_OID)
        _string(index["indexer"], "packet.index.indexer", max_length=64, min_length=1)
    elif isinstance(index, dict) and index.get("mode") == "view":
        # A working-tree view is not a commit-pinned index; Orchid only accepts packets built from the commit.
        raise _fail("packet.index.mode 'view' is not accepted (only commit-pinned packets)")
    else:
        raise _fail("packet.index must be a commit-pinned index")
    budget = _object(document["budget"], "packet.budget", {"tokens", "used"})
    if not _is_int(budget["tokens"], MIN_TOKEN_BUDGET, MAX_TOKEN_BUDGET) or not _is_int(budget["used"], 0):
        raise _fail("packet.budget values are out of range")
    if not isinstance(document["items"], list):
        raise _fail("packet.items must be an array")
    for position, item in enumerate(document["items"]):
        _check_item(item, f"packet.items[{position}]")
    knowledge = _object(document["knowledge"], "packet.knowledge", {"facts", "links"})
    if not isinstance(knowledge["facts"], list) or not isinstance(knowledge["links"], list):
        raise _fail("packet.knowledge facts and links must be arrays")
    omitted = _object(document["omitted"], "packet.omitted", {"candidates", "byReason"})
    by_reason = _object(omitted["byReason"], "packet.omitted.byReason", {"budget", "duplicate"}, {"evidence"})
    if not _is_int(omitted["candidates"], 0) or not all(_is_int(count, 0) for count in by_reason.values()):
        raise _fail("packet.omitted counts must be integers >= 0")
    _string(document["digest"], "packet.digest", pattern=_DIGEST)
    return document


def _check_item(item: Any, where: str) -> None:
    value = _object(
        item, where, {"kind", "path", "range", "blob", "fileSha256", "chunkHash", "tier"}, {"symbol", "reason", "content"}
    )
    if value["kind"] != "chunk":
        raise _fail(f"{where}.kind must be 'chunk'")
    path = _string(value["path"], f"{where}.path")
    if not _valid_path(path):
        raise _fail(f"{where}.path is not a safe repository-relative path")
    span = _object(value["range"], f"{where}.range", {"startByte", "endByte", "startLine", "endLine"})
    if not (_is_int(span["startByte"], 0) and _is_int(span["endByte"], 1) and _is_int(span["startLine"], 1) and _is_int(span["endLine"], 1)):
        raise _fail(f"{where}.range values are out of range")
    _string(value["blob"], f"{where}.blob", pattern=_OID)
    _string(value["fileSha256"], f"{where}.fileSha256", pattern=_SHA256)
    _string(value["chunkHash"], f"{where}.chunkHash", pattern=_SHA256)
    if "symbol" in value:
        _string(value["symbol"], f"{where}.symbol", min_length=1, max_length=512)
    if value["tier"] not in {"full", "ref"}:
        raise _fail(f"{where}.tier must be 'full' or 'ref'")
    if "reason" in value:
        reason = _object(value["reason"], f"{where}.reason", {"rank", "score", "signals"})
        signals = reason["signals"]
        if not _is_int(reason["rank"], 1) or not _is_int(reason["score"]):
            raise _fail(f"{where}.reason rank/score must be integers")
        if not isinstance(signals, list) or not all(isinstance(s, str) and 0 < len(s) <= 256 for s in signals):
            raise _fail(f"{where}.reason.signals must be an array of strings")
    elif value["tier"] == "full":
        raise _fail(f"{where}.reason is required for full items")
    if "content" in value:
        if value["tier"] == "ref":
            raise _fail(f"{where}: a ref item cannot carry content")
        _string(value["content"], f"{where}.content")


# --- Git object access (reads objects only; never executes repository code) ---------------------------------


def _git(repo: Path, *args: str, binary: bool = False) -> Any:
    command = ["git", "-C", str(repo), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull, *args]
    try:
        done = subprocess.run(command, check=False, capture_output=True, timeout=GIT_TIMEOUT_SECONDS, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ContextProviderFailure("commit_unavailable", f"git {args[0]} failed: {type(error).__name__}") from None
    if done.returncode != 0:
        raise ContextProviderFailure("commit_unavailable", f"git {args[0]} exited {done.returncode}")
    return done.stdout if binary else done.stdout.decode("utf-8", "surrogateescape")


def _pinned_tree(repo: Path, commit: str) -> dict[str, tuple[str, str]]:
    kind = _git(repo, "cat-file", "-t", commit).strip()
    resolved = _git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}").strip() if kind == "commit" else ""
    if resolved != commit:
        raise ContextProviderFailure("commit_unavailable", "base_sha is not a commit in the task checkout")
    tree: dict[str, tuple[str, str]] = {}
    for record in _git(repo, "ls-tree", "-r", "-z", "--full-tree", commit).split("\x00"):
        if not record:
            continue
        meta, _, name = record.partition("\t")
        mode, object_type, oid = meta.split(" ")
        if object_type == "blob" and mode in {"100644", "100755"}:
            tree[name] = (mode, oid)
    return tree


def _read_blob(repo: Path, oid: str) -> bytes:
    data: bytes = _git(repo, "cat-file", "blob", oid, binary=True)
    algorithm = hashlib.sha1 if len(oid) == 40 else hashlib.sha256
    if algorithm(b"blob %d\x00" % len(data) + data).hexdigest() != oid:
        raise ContextProviderFailure("blob", "blob bytes do not hash to the object id")
    return data


def _line_at(blob: bytes, byte: int) -> int:
    return 1 + blob.count(b"\n", 0, byte)


def verify_items(packet: Mapping[str, Any], repo: Path) -> tuple[VerifiedItem, ...]:
    """Check every item against Git objects of the pinned commit. Raises ``ContextProviderFailure`` on the first problem."""

    commit = packet["project"]["commit"]
    tree = _pinned_tree(repo, commit)
    blobs: dict[str, bytes] = {}
    seen_hashes: set[str] = set()
    seen_ranges: set[tuple[str, int, int]] = set()
    verified: list[VerifiedItem] = []
    for position, item in enumerate(packet["items"]):
        at = f"items[{position}]"
        span = item["range"]
        start, end = span["startByte"], span["endByte"]
        range_key = (item["path"], start, end)
        if item["chunkHash"] in seen_hashes or range_key in seen_ranges:
            raise ContextProviderFailure("duplicate", at)
        seen_hashes.add(item["chunkHash"])
        seen_ranges.add(range_key)
        if "reason" in item and item["reason"]["rank"] != position + 1:
            raise ContextProviderFailure("rank", at)
        entry = tree.get(item["path"])
        if entry is None:
            raise ContextProviderFailure("path", at)
        if entry[1] != item["blob"]:
            raise ContextProviderFailure("blob", f"{at}: not the blob at the pinned commit")
        if item["blob"] not in blobs:
            blobs[item["blob"]] = _read_blob(repo, item["blob"])
        blob = blobs[item["blob"]]
        if _sha256(blob) != item["fileSha256"]:
            raise ContextProviderFailure("file_sha256", at)
        if end <= start or end > len(blob):
            raise ContextProviderFailure("range", f"{at}: bytes outside the blob")
        last = _line_at(blob, end - 1)
        # The chunker counts the empty line after a final newline, so a range ending right after one may name it.
        last_ok = span["endLine"] == last or (blob[end - 1] == 0x0A and span["endLine"] == last + 1)
        on_lines = (start == 0 or blob[start - 1] == 0x0A) and (end == len(blob) or blob[end - 1] == 0x0A or blob[end] == 0x0A)
        if not on_lines or _line_at(blob, start) != span["startLine"] or not last_ok:
            raise ContextProviderFailure("range", f"{at}: not on line boundaries or line numbers differ")
        piece = blob[start:end]
        trimmed = piece[:-1] if blob[end - 1] == 0x0A else piece
        extended = blob[start : end + 1] if end < len(blob) and blob[end] == 0x0A else piece
        if item["chunkHash"] not in {_sha256(piece), _sha256(trimmed), _sha256(extended)}:
            raise ContextProviderFailure("chunk_hash", at)
        try:
            text = piece.decode("utf-8")
        except UnicodeDecodeError:
            raise ContextProviderFailure("content", f"{at}: range is not valid UTF-8") from None
        if item["tier"] == "full":
            if "content" not in item or item["content"] != text:
                raise ContextProviderFailure("content", at)
        verified.append(
            VerifiedItem(
                path=item["path"], blob=item["blob"], file_sha256=item["fileSha256"], chunk_hash=item["chunkHash"],
                start_byte=start, end_byte=end, start_line=span["startLine"], end_line=span["endLine"],
                rank=position + 1, tier=item["tier"], symbol=item.get("symbol"),
                content=text if item["tier"] == "full" else None,
                content_sha256=_sha256(piece) if item["tier"] == "full" else None,
            )
        )
    return tuple(verified)


def _reject_invalid_scalars(value: Any) -> None:
    """JSON text may spell a lone surrogate (``\\ud800``); it is not a Unicode scalar and cannot be UTF-8 encoded."""

    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                raise ContextProviderFailure("output_not_json", "invalid unicode scalar") from None
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def check_packet_text(text: str, request: Mapping[str, Any], repo: Path) -> tuple[dict[str, Any], tuple[VerifiedItem, ...]]:
    """The whole Python verification of a packet's raw bytes. Returns the parsed packet and its verified items.

    Fails closed: any rejection, and any unexpected error, surfaces as a ContextProviderFailure.
    """

    try:
        return _check_packet_text(text, request, repo)
    except ContextProviderFailure:
        raise
    except Exception as error:  # noqa: BLE001 - nothing a hostile packet does may escape as a crash
        raise ContextProviderFailure("schema", f"unexpected {type(error).__name__}") from None


def _check_packet_text(text: str, request: Mapping[str, Any], repo: Path) -> tuple[dict[str, Any], tuple[VerifiedItem, ...]]:

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        keys = [key for key, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate object key")
        return dict(pairs)

    def reject_constant(name: str) -> Any:
        raise ValueError(f"non-JSON constant {name}")

    try:
        parsed = json.loads(text, object_pairs_hook=reject_duplicates, parse_constant=reject_constant, parse_float=lambda s: (_ for _ in ()).throw(ValueError("float")))
    except (ValueError, RecursionError):
        raise ContextProviderFailure("output_not_json") from None
    _reject_invalid_scalars(parsed)
    packet = validate_packet_schema(parsed)
    body = text[:-1] if text.endswith("\n") else text
    if canonical_json(packet) != body:
        raise ContextProviderFailure("not_canonical")
    without_digest = {key: value for key, value in packet.items() if key != "digest"}
    if f"sha256:{_sha256(canonical_json(without_digest).encode('utf-8'))}" != packet["digest"]:
        raise ContextProviderFailure("digest")
    commit = request["commit"]
    if (
        packet["request"] != request
        or packet["project"]["commit"] != commit
        or packet["index"]["commit"] != commit
        or packet["budget"]["tokens"] != request["budget"]["tokens"]
    ):
        raise ContextProviderFailure("request_mismatch")
    if packet["knowledge"]["facts"] or packet["knowledge"]["links"]:
        raise ContextProviderFailure("knowledge_unverifiable")
    omitted = packet["omitted"]
    by_reason = omitted["byReason"]
    if omitted["candidates"] != len(packet["items"]) + by_reason["budget"] + by_reason["duplicate"] + by_reason.get("evidence", 0):
        raise ContextProviderFailure("budget", "omitted candidates do not add up")
    if packet["budget"]["used"] > packet["budget"]["tokens"]:
        raise ContextProviderFailure("budget", "used exceeds the token budget")
    return packet, verify_items(packet, repo)


def _parse_impact_json(
    text: str,
    changed_files: Sequence[str],
    *,
    required_files: Sequence[str] | None = None,
) -> tuple[str, tuple[ImpactedEntry, ...], str, str, frozenset[str]]:
    """Validate ``contextos impact --json`` output.

    Returns ``(status, entries, code, detail, indexed_files)`` where ``status`` is ``"ok"``, ``"partial"``, or
    ``"unavailable"``. Fails closed on malformed JSON, unknown/missing coverage, truncation, warnings, stale items,
    missing ``changes``, or any required changed file lacking a non-empty ``refs`` entry.
    """

    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        keys = [key for key, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("duplicate object key")
        return dict(pairs)

    def reject_constant(name: str) -> Any:
        raise ValueError(f"non-JSON constant {name}")

    try:
        parsed = json.loads(text, object_pairs_hook=reject_duplicates, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        return ("unavailable", (), "output_not_json", "", frozenset())
    try:
        _reject_invalid_scalars(parsed)
    except ContextProviderFailure as failure:
        return ("unavailable", (), failure.code, failure.detail, frozenset())
    if not isinstance(parsed, dict):
        return ("unavailable", (), "schema", "impact output must be a JSON object", frozenset())

    if parsed.get("truncated") is True:
        return ("partial", (), "impact_truncated", "truncated=true", frozenset())
    truncation = parsed.get("truncation")
    if isinstance(truncation, dict) and (truncation.get("resultLimit") is True or truncation.get("depthLimit") is True):
        return ("partial", (), "impact_truncated", "result or depth limit reached", frozenset())
    pagination = parsed.get("pagination")
    if isinstance(pagination, dict) and pagination.get("hasMore") is True:
        return ("partial", (), "impact_truncated", "pagination has more results", frozenset())

    warnings = parsed.get("warnings")
    if warnings is not None:
        if not isinstance(warnings, list) or not all(isinstance(w, str) for w in warnings):
            return ("unavailable", (), "schema", "warnings must be a list of strings", frozenset())
        if warnings:
            return ("partial", (), "impact_warnings", f"{len(warnings)} warning(s)", frozenset())

    coverage = parsed.get("coverage")
    if not isinstance(coverage, dict):
        return ("partial", (), "coverage_unknown", "missing coverage object", frozenset())
    if coverage.get("partial") is True or coverage.get("status") in {"partial", "unknown", "incomplete"}:
        return ("partial", (), "coverage_partial", "coverage marked partial or unknown", frozenset())
    unknown_repos = coverage.get("unknownRepos")
    if unknown_repos is not None:
        if not isinstance(unknown_repos, list):
            return ("unavailable", (), "schema", "coverage.unknownRepos must be a list", frozenset())
        if unknown_repos:
            return ("partial", (), "unknown_repos", f"{len(unknown_repos)} unknown repo(s)", frozenset())
    if "repos" in coverage:
        repos = coverage["repos"]
        if not isinstance(repos, list) or not repos or not all(isinstance(r, dict) for r in repos):
            return ("partial", (), "no_index_data", "coverage.repos is empty or invalid", frozenset())
        if any(r.get("hasData") is not True for r in repos):
            return ("partial", (), "no_index_data", "one or more repos lack index data", frozenset())
    elif coverage.get("complete") is not True:
        return ("partial", (), "coverage_partial", "coverage is not complete", frozenset())

    raw_impacted = parsed.get("impacted")
    if not isinstance(raw_impacted, list):
        return ("unavailable", (), "schema", "impacted must be a list", frozenset())
    entries: list[ImpactedEntry] = []
    for index, item in enumerate(raw_impacted):
        if not isinstance(item, dict):
            return ("unavailable", (), "schema", f"impacted[{index}] must be an object", frozenset())
        item_status = item.get("status", "verified")
        if item_status in {"stale", "proposed"}:
            return ("partial", (), "unverified_impact_item", f"impacted[{index}] status={item_status}", frozenset())
        if not isinstance(item_status, str):
            return ("unavailable", (), "schema", f"impacted[{index}].status must be a string", frozenset())
        file_path = item.get("file")
        if not isinstance(file_path, str) or not _valid_path(file_path):
            return ("unavailable", (), "schema", f"impacted[{index}].file is not a safe relative path", frozenset())
        symbol = item.get("symbol")
        if symbol is not None and (not isinstance(symbol, str) or not symbol or len(symbol) > 512):
            return ("unavailable", (), "schema", f"impacted[{index}].symbol is invalid", frozenset())
        relation = item.get("relation", "")
        confidence = item.get("confidence", "")
        entries.append(
            ImpactedEntry(
                file=file_path,
                symbol=symbol,
                relation=relation if isinstance(relation, str) else "",
                confidence=confidence if isinstance(confidence, str) else "",
                status=item_status,
            )
        )

    changes = parsed.get("changes")
    if changes is None:
        return ("partial", (), "unindexed_changed_file", "missing changes report", frozenset())
    if not isinstance(changes, list) or not all(isinstance(c, dict) for c in changes):
        return ("unavailable", (), "schema", "changes must be a list of objects", frozenset())
    indexed_files: set[str] = set()
    for change in changes:
        path = change.get("file")
        refs = change.get("refs")
        if isinstance(path, str) and isinstance(refs, list) and refs and all(isinstance(r, str) and r for r in refs):
            indexed_files.add(path)
    targets = changed_files if required_files is None else required_files
    for path in targets:
        if path not in indexed_files:
            return ("partial", (), "unindexed_changed_file", path, frozenset())

    return ("ok", tuple(entries), "", "", frozenset(indexed_files))


# --- the provider -------------------------------------------------------------------------------------------


@dataclass
class ContextOSProvider:
    """Fetches and verifies a ContextOS pack for one task. Never raises for provider-side failures."""

    settings: ContextProviderSettings
    env: Mapping[str, str] | None = None
    last_diagnostic: dict[str, Any] = field(default_factory=dict)

    def fetch(self, task: Mapping[str, Any], *, role: str = "implement") -> ProviderResult:
        if not self.settings.enabled:  # defensive: callers build a provider only when enabled
            return ProviderResult((), {"provider": "contextos", "status": "disabled"})
        try:
            request = build_request(task, self.settings, role=role)
            text = self._run(["pack", "-"], input_text=json.dumps(request, sort_keys=True))
            packet, items = check_packet_text(text, request, Path(str(task["repo_path"])).resolve())
            if self.settings.cli_verify:
                self._cli_verify(text, Path(str(task["repo_path"])).resolve())
        except ContextProviderFailure as failure:
            result = ProviderResult((), self._failure_diagnostic(failure))
        else:
            result = ProviderResult(items, self._ok_diagnostic(packet, items))
        self.last_diagnostic = result.diagnostic
        return result

    def impact(
        self,
        task: Mapping[str, Any],
        *,
        worktree: Path,
        base_sha: str,
        candidate_sha: str,
        changed_files: Sequence[str],
        required_files: Sequence[str] | None = None,
        depth: int = 2,
    ) -> ImpactQueryResult:
        """Query ``contextos impact --json`` for the candidate diff. Never raises for provider-side failures."""

        if not self.settings.enabled:
            return ImpactQueryResult("disabled", (), {"provider": "contextos", "status": "disabled"})
        try:
            if not _OID.fullmatch(base_sha) or not _OID.fullmatch(candidate_sha):
                raise ContextProviderFailure("config_invalid", "base_sha or candidate_sha is not a full object id")
            project = project_identity(task, self.settings)
            diff_text: str = _git(
                worktree, "diff", "--no-renames", "--no-ext-diff", "--no-textconv", base_sha, candidate_sha
            )
            with tempfile.TemporaryDirectory(prefix="orchid-impact-") as neutral_dir:
                text = self._run(
                    ["impact", "--json", "--project", project, "--diff-file", "-", "--depth", str(int(depth))],
                    input_text=diff_text,
                    cwd=Path(neutral_dir),
                )
        except ContextProviderFailure as failure:
            diag: dict[str, Any] = {
                "provider": "contextos",
                "status": "unavailable",
                "code": failure.code,
                "reason": REASONS.get(failure.code, "contextos impact failed"),
            }
            if failure.detail:
                diag["detail"] = failure.detail
            return ImpactQueryResult("unavailable", (), diag)

        status, entries, code, detail, indexed_files = _parse_impact_json(
            text, changed_files, required_files=required_files
        )
        if status != "ok":
            diag = {
                "provider": "contextos",
                "status": status,
                "code": code,
                "reason": REASONS.get(code, "contextos impact incomplete"),
            }
            if detail:
                diag["detail"] = detail
            return ImpactQueryResult(status, (), diag)
        return ImpactQueryResult(
            "ok",
            entries,
            {
                "provider": "contextos",
                "status": "ok",
                "impacted_count": len(entries),
                "depth": int(depth),
            },
            indexed_files=indexed_files,
        )

    # -- subprocess ----------------------------------------------------------------------------------------

    _ENV_ALLOWLIST = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "USER", "LOGNAME")
    _SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|AUTH", re.IGNORECASE)

    def _child_env(self) -> dict[str, str]:
        """A minimal allowlisted environment plus explicit config; token-like variables are never passed."""

        env = {name: os.environ[name] for name in self._ENV_ALLOWLIST if name in os.environ}
        for name, value in (self.env or {}).items():
            if not self._SECRET_NAME.search(name):
                env[name] = value
        return env

    def _run(self, args: Sequence[str], *, input_text: str | None = None, cwd: Path | None = None) -> str:
        command = [self.settings.binary, *args]
        try:
            process = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=self._child_env(),
                cwd=str(cwd) if cwd is not None else None,
                start_new_session=True,  # so a timeout can stop ContextOS's whole process group
            )
        except FileNotFoundError:
            raise ContextProviderFailure("binary_missing") from None
        except PermissionError:
            raise ContextProviderFailure("binary_missing", "not executable") from None
        except OSError as error:
            raise ContextProviderFailure("process_error", type(error).__name__) from None
        assert process.stdin is not None and process.stdout is not None
        payload = input_text.encode("utf-8") if input_text is not None else b""

        def feed() -> None:
            try:
                process.stdin.write(payload)  # type: ignore[union-attr]
                process.stdin.close()  # type: ignore[union-attr]
            except (OSError, ValueError):
                pass

        chunks: list[bytes] = []
        state = {"size": 0, "exceeded": False}

        def drain() -> None:
            try:
                while True:
                    chunk = process.stdout.read1(65536)  # type: ignore[union-attr]
                    if not chunk:
                        return
                    state["size"] += len(chunk)
                    if state["size"] > MAX_OUTPUT_BYTES:
                        state["exceeded"] = True
                        self._signal_group(process)  # a hard cap: stop the producer, keep nothing more
                        return
                    chunks.append(chunk)
            except (OSError, ValueError):
                return

        writer = threading.Thread(target=feed, daemon=True)
        reader = threading.Thread(target=drain, daemon=True)
        writer.start()
        reader.start()
        reader.join(self.settings.timeout_seconds)
        if reader.is_alive():
            self._kill(process)
            raise ContextProviderFailure("timeout")
        if state["exceeded"]:
            self._kill(process)
            raise ContextProviderFailure("output_too_large")
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._kill(process)
            raise ContextProviderFailure("timeout") from None
        stdout = b"".join(chunks)
        if process.returncode != 0:
            raise ContextProviderFailure("nonzero_exit", self._error_code(stdout))
        try:
            return stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise ContextProviderFailure("output_not_json", "not UTF-8") from None

    @staticmethod
    def _signal_group(process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                process.kill()
            except OSError:
                pass

    @classmethod
    def _kill(cls, process: subprocess.Popen[bytes]) -> None:
        cls._signal_group(process)
        try:
            process.wait(timeout=5)
        except Exception:  # noqa: BLE001 - best effort reaping
            pass

    @staticmethod
    def _error_code(stdout: bytes) -> str:
        """ContextOS prints ``{"error": {"code": ...}}`` on failure; keep only a sanitised code."""

        try:
            code = json.loads(stdout.decode("utf-8"))["error"]["code"]
        except Exception:  # noqa: BLE001
            return ""
        return code if isinstance(code, str) and re.fullmatch(r"[a-z_]{1,64}", code) else ""

    def _cli_verify(self, text: str, repo: Path) -> None:
        with tempfile.TemporaryDirectory(prefix="orchid-pack-") as directory:
            packet_file = Path(directory) / "packet.json"
            packet_file.write_text(text, encoding="utf-8")
            try:
                self._run(["pack", "verify", str(packet_file), "--repo", str(repo)])
            except ContextProviderFailure as failure:
                raise ContextProviderFailure("cli_verify_failed", failure.code) from None

    # -- diagnostics ---------------------------------------------------------------------------------------

    @staticmethod
    def _failure_diagnostic(failure: ContextProviderFailure) -> dict[str, Any]:
        diagnostic: dict[str, Any] = {
            "provider": "contextos",
            "status": "unavailable",
            "code": failure.code,
            "reason": REASONS.get(failure.code, "context provider failed"),
            "context": "none: the task proceeds without ContextOS context",
        }
        if failure.detail:
            diagnostic["detail"] = failure.detail
        return diagnostic

    @staticmethod
    def _ok_diagnostic(packet: Mapping[str, Any], items: Sequence[VerifiedItem]) -> dict[str, Any]:
        return {
            "provider": "contextos",
            "status": "ok",
            "pack_digest": packet["digest"],
            "commit": packet["project"]["commit"],
            "contextos_version": packet["engine"]["contextos"],
            "verified_items": len(items),
            "reference_items": sum(1 for item in items if item.tier == "ref"),
        }


def provider_from_policy(policy: Any, *, env: Mapping[str, str] | None = None) -> ContextOSProvider | None:
    """The provider for a standing policy, or None (the default) unless it opts in with ``context_provider.enabled``."""

    settings = getattr(policy, "context_provider", None)
    if settings is None or not settings.enabled:
        return None
    return ContextOSProvider(settings, env=env)
