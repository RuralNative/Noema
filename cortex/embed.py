# Modified 2026 by the RuralNative/cortex contributors (see NOTICE, CHANGELOG.md):
# optional bounded batching, error codes, model identity and exact-reuse keys.
# Original: Gustav-Proxi/cortex, Apache License 2.0.
"""Embeddings via Ollama (nomic-embed-text), fully local.

nomic-embed-text needs task prefixes:
  - documents are stored with  "search_document: <text>"
  - queries are embedded with  "search_query: <text>"
Getting this wrong silently tanks retrieval quality, so it is enforced here.

Two request modes, chosen by CORTEX_EMBED_BATCH (off by default):
  - off: one POST /api/embeddings per text (the upstream behaviour).
  - on:  POST /api/embed with up to CORTEX_EMBED_BATCH_SIZE inputs per call.
         The response must contain exactly one vector per input, each of
         EMBED_DIM finite numbers; otherwise the whole batch fails (EmbedError)
         and nothing from it is used. Ollama's API docs describe `input` as a
         string or list and `embeddings` as the corresponding list; Cortex
         TRUSTS that the i-th vector belongs to the i-th input (it can verify
         count, width and values, not order).
         Queries use the same endpoint so query and document vectors match.

`document_key()` is the exact-reuse cache key for an embedded chunk; it covers
every input that can change the stored vector (see docs/SPEC.md §6).
"""
from __future__ import annotations

import hashlib
import json
import math
import urllib.error
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Iterable

from . import config, memory

DOC_PREFIX = "search_document: "
QUERY_PREFIX = "search_query: "
KEY_VERSION = "embed-key-v1"


class EmbedError(RuntimeError):
    """Embedding failed. `code` is a short, content-free reason that is safe to
    log or persist (unreachable, http_<status>, bad_response, no_embedding,
    bad_dimension, bad_batch_count); the message is for interactive callers."""

    def __init__(self, message: str, code: str = "error"):
        super().__init__(message)
        self.code = code


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# A locally approved embedding endpoint must not silently forward inputs
# through an environment proxy or redirect them to a different host.
_local_provider = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _request(path: str, payload: dict | None = None, timeout: float = 120) -> dict:
    from urllib.parse import urlsplit
    config.require("semantic")
    host = urlsplit(config.OLLAMA_HOST)
    if host.scheme not in {"http", "https"} or host.username is not None or host.query or host.fragment:
        raise ValueError("invalid provider URL")
    if host.hostname not in {"127.0.0.1", "localhost", "::1"}:
        config.require("network")
    url = f"{config.OLLAMA_HOST}{path}"
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    try:
        send = urllib.request.urlopen if "network" in config.CAPABILITIES else _local_provider.open
        with send(req, timeout=timeout) as resp:
            limit = min(16_000_000, config.MEMORY_BYTES // 128)
            raw = resp.read(limit + 1)
            memory.check("provider_response", len(raw), limit)
            if len(raw) > 65536:
                memory.admit("provider_response", len(raw) * 32)
            return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as e:
        e.close()
        raise EmbedError(f"Ollama request to {url} failed: HTTP {e.code}",
                         code=f"http_{e.code}") from e
    except urllib.error.URLError as e:  # connection refused, model missing, etc.
        raise EmbedError(
            f"Ollama request to {url} failed: {e}. "
            "Is Ollama running and is the model pulled? Try: ollama pull "
            f"{config.EMBED_MODEL}", code="unreachable"
        ) from e
    except (ValueError, OSError) as e:  # bad JSON, reset connection, timeout
        raise EmbedError(f"Ollama request to {url} failed: {type(e).__name__}",
                         code="bad_response") from e


def _post(path: str, payload: dict) -> dict:
    return _request(path, payload)


def _check(vec) -> list[float]:
    """Validate one provider vector: a list of exactly EMBED_DIM finite numbers.
    Anything else (NaN/Infinity, strings, booleans, nulls, nested lists) is
    refused here, before the indexer ever touches the store."""
    if not isinstance(vec, list) or not vec:
        raise EmbedError(f"No embedding returned for model {config.EMBED_MODEL}",
                         code="no_embedding")
    if len(vec) != config.EMBED_DIM:
        raise EmbedError(
            f"Embedding dim {len(vec)} != configured {config.EMBED_DIM}. "
            "Set CORTEX_EMBED_DIM to match the model.", code="bad_dimension"
        )
    for x in vec:
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
            raise EmbedError("embedding contains a non-finite or non-numeric value",
                             code="bad_value")
    return [float(x) for x in vec]


def _embed_one(text: str) -> list[float]:
    if config.EMBED_BATCH:
        return _embed_batch([text])[0]
    out = _post("/api/embeddings", {"model": config.EMBED_MODEL, "prompt": text})
    return _check(out.get("embedding"))


def _embed_batch(texts: list[str]) -> list[list[float]]:
    out = _post("/api/embed", {"model": config.EMBED_MODEL, "input": texts})
    vecs = out.get("embeddings")
    if not isinstance(vecs, list) or len(vecs) != len(texts):
        got = len(vecs) if isinstance(vecs, list) else 0
        raise EmbedError(f"batch embed returned {got} vector(s) for {len(texts)} input(s)",
                         code="bad_batch_count")
    return [_check(v) for v in vecs]


def embed_documents(texts: Iterable[str]) -> list[list[float]]:
    items = []
    size = 0
    for text in texts:
        size += 512 + len(text)*16 + config.EMBED_DIM*48
        memory.check("embedding_inputs", size, config.MEMORY_BYTES // 8)
        items.append(DOC_PREFIX + text)
    if size > 65536:
        memory.admit("embedding_inputs", size)
    if not config.EMBED_BATCH:
        return [_embed_one(t) for t in items]
    out: list[list[float]] = []
    i = 0
    while i < len(items):
        width = memory.batch_size()
        out.extend(_embed_batch(items[i:i + width]))
        i += width
    return out


_queries = ContextVar("query_vectors", default=None)


class _Batch:
    def __init__(self):
        self.lock = Lock()
        self.active = True


@contextmanager
def query_cache():
    """Opt in for one trusted batch. Never cache search results or source data."""
    batch = _Batch()
    token = _queries.set(batch)
    try:
        yield
    finally:
        # Copied contexts can outlive their parent. Invalidate their view too.
        with batch.lock:
            batch.active = False
            memory.clear_caches(batch)
        _queries.reset(token)


class _QueryVector(list):
    def __init__(self, values, identity, text):
        super().__init__(values)
        self.identity = identity
        self.text = text


def embed_query(text: str) -> list[float]:
    config.require("semantic")
    memory.check("query", len(text)*16, config.MEMORY_BYTES // 16)
    prompt = QUERY_PREFIX + text
    batch = _queries.get()
    if batch is None or not batch.active:
        return _QueryVector(_embed_one(prompt), None, text)
    # A hit still requires a live provider check, including network policy.
    identity = model_identity(refresh=True)
    if not is_verifiable(identity):
        raise EmbedError("cannot verify query model", code="unknown_identity")
    key = identity, hashlib.sha256(prompt.encode()).digest()
    with batch.lock:
        values = memory.lookup(batch, key) if batch.active else None
    if values is None:
        values = tuple(_embed_one(prompt))
        if model_identity(refresh=True) != identity:
            raise EmbedError("query model changed", code="model_changed")
        with batch.lock:
            if batch.active:
                charge = 1024 + 4*len(identity) + 40*len(values)
                memory.cached(batch, key, charge, lambda: values, count=64)
    return _QueryVector(values, identity, text)


# --- model identity + exact reuse key ----------------------------------------

_IDENTITY: dict[tuple, str] = {}
UNKNOWN = "unknown"


def _model_digest() -> str:
    """The pulled model's digest from Ollama's /api/tags, or "unknown". A digest
    change (re-pulled weights under the same name) changes every cache key.
    With an unknown digest the weights can't be identified, so the indexer
    disables reuse and never treats a snapshot as current (see is_verifiable)."""
    try:
        tags = _request("/api/tags", None, timeout=10)
    except EmbedError:
        return UNKNOWN
    want = {config.EMBED_MODEL, f"{config.EMBED_MODEL}:latest"}
    for m in tags.get("models") or []:
        if m.get("name") in want or m.get("model") in want:
            return str(m.get("digest") or UNKNOWN)
    return UNKNOWN


def model_identity(refresh: bool = False) -> str:
    """Everything about the embedding provider that can change a vector:
    provider, host, model name + digest, dimension and endpoint. Cached per
    process; `refresh=True` re-queries the digest (the indexer does this once
    per build / watcher batch, so a re-pulled model is noticed)."""
    k = (config.OLLAMA_HOST, config.EMBED_MODEL, config.EMBED_DIM, config.EMBED_BATCH)
    if refresh or k not in _IDENTITY:
        endpoint = "api/embed" if config.EMBED_BATCH else "api/embeddings"
        observed = (f"provider=ollama|host={config.OLLAMA_HOST}"
                    f"|model={config.EMBED_MODEL}@{_model_digest()}"
                    f"|dim={config.EMBED_DIM}|endpoint={endpoint}")
        if len(_IDENTITY) >= 8:
            _IDENTITY.clear()
        memory.check("model_identity", len(observed)*4, 16384)
        _IDENTITY[k] = observed
        return observed
    return _IDENTITY[k]


def is_verifiable(identity: str) -> bool:
    """False when the model digest is unknown: such vectors are never reused
    and such snapshots are never considered current."""
    return f"@{UNKNOWN}|" not in identity


def reset_identity_cache() -> None:
    _IDENTITY.clear()


def document_input(heading: str, text: str) -> str:
    """The exact (un-prefixed) text embedded for a chunk: the heading breadcrumb
    sharpens recall for short chunks, so it is part of the input."""
    return f"{heading}\n{text}" if heading else text


def index_signature(identity: str, chunker: str) -> str:
    """Everything except the text itself that determines a file's stored
    chunks and vectors. A file whose recorded signature differs is re-indexed
    even if its bytes are unchanged."""
    return json.dumps([KEY_VERSION, identity, chunker, DOC_PREFIX], ensure_ascii=False)


def document_key(identity: str, chunker: str, doc_input: str) -> str:
    """Exact-reuse key: model identity (name, digest, dim, endpoint), task prefix,
    chunker version + settings, and the exact embedded input (heading included)."""
    payload = json.dumps([KEY_VERSION, identity, chunker, DOC_PREFIX, doc_input],
                         ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
