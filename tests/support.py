"""Shared test scaffolding: an isolated temp vault + index per test and a fake
Ollama server on an ephemeral loopback port.

Imported BEFORE any `cortex` module so config never sees a real vault/DB: the
environment points at a throwaway directory, and every test case re-points
`config.VAULT_PATH` / `config.DB_PATH` at its own temp dirs. All note content is
synthetic.
"""
from __future__ import annotations

import atexit
import contextlib
import gc
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import threading
import unittest
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

_BOOT = Path(tempfile.mkdtemp(prefix="cortex-test-boot-"))
atexit.register(shutil.rmtree, _BOOT, True)
(_BOOT / "vault").mkdir()
os.environ["CORTEX_VAULT"] = str(_BOOT / "vault")
os.environ["CORTEX_DB"] = str(_BOOT / "db" / "index.db")
os.environ["CORTEX_EMBED_DIM"] = "16"
os.environ["CORTEX_CAPABILITIES"] = "write,destructive,semantic,semantic-watch,graph,recall,http,http-write"
os.environ["CORTEX_HTTP_API_PORT"] = "0"
os.environ["OLLAMA_HOST"] = "http://127.0.0.1:9"      # replaced per test
for _k in ("CORTEX_TRASH_DIR", "CORTEX_EMBED_MODEL", "CORTEX_CHUNK_CHARS",
           "CORTEX_CHUNK_OVERLAP", "CORTEX_MAX_INDEX_FILE_BYTES", "CORTEX_INDEX_EXTENSIONS",
           "CORTEX_EXTRA_ROOTS", "CORTEX_LOCK_DIR", "CORTEX_EMBED_BATCH",
           "CORTEX_LOG_PATHS", "CORTEX_ALLOW_EXEC"):
    os.environ.pop(_k, None)

from cortex import config, embed, store  # noqa: E402

DIM = 16


@contextlib.contextmanager
def opendb():
    """A store connection that is always closed (no ResourceWarning leaks)."""
    db = store.connect()
    try:
        yield db
    finally:
        db.close()


def fake_vector(text: str, dim: int = DIM) -> list[float]:
    """Deterministic bag-of-words vector, so related texts land near each other."""
    v = [0.0] * dim
    for tok in re.findall(r"\w+", text.lower()):
        if tok in ("search_document", "search_query"):
            continue
        h = int(hashlib.sha256(tok.encode()).hexdigest(), 16)
        v[h % dim] += 1.0
    v[0] += 0.01
    return v


class FakeOllama:
    """Implements /api/embeddings, /api/embed and /api/tags. Inputs containing
    FAIL_EMBED get an HTTP 500. Records every embedded input in `inputs`."""

    def __init__(self) -> None:
        self.inputs: list[str] = []
        self.batch_calls = 0
        self.tags_calls = 0
        self.digest = "sha256:model-a"     # None: /api/tags doesn't list the model
        self.dim = DIM
        self.short_batch = False      # return one vector fewer than asked
        self.poison = None            # (value,) -> put value at index 3 of every vector
        self.hook = None              # callable(text) run before answering
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/tags":
                    outer.tags_calls += 1
                    if outer.digest is None:        # model not listed -> digest unknown
                        return self._send(200, {"models": []})
                    return self._send(200, {"models": [
                        {"name": "nomic-embed-text:latest", "digest": outer.digest}]})
                self._send(404, {"error": "nope"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/api/embeddings":
                    texts = [data.get("prompt", "")]
                elif self.path == "/api/embed":
                    texts = list(data.get("input", []))
                    outer.batch_calls += 1
                else:
                    return self._send(404, {"error": "nope"})
                for t in texts:
                    if outer.hook:
                        outer.hook(t)
                    if "FAIL_EMBED" in t:
                        return self._send(500, {"error": "injected failure"})
                outer.inputs.extend(texts)
                vecs = [fake_vector(t, outer.dim) for t in texts]
                if self.path != "/api/embeddings":
                    vecs = [[x / (math.sqrt(sum(y * y for y in v)) or 1) for x in v] for v in vecs]
                if outer.poison is not None:
                    for v in vecs:
                        v[3] = outer.poison[0]
                if self.path == "/api/embeddings":
                    return self._send(200, {"embedding": vecs[0]})
                if outer.short_batch:
                    vecs = vecs[:-1]
                self._send(200, {"embeddings": vecs})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class VaultTestCase(unittest.TestCase):
    """Fresh temp vault + DB + lock dir + fake Ollama for every test."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="cortex-test-"))
        self.vault = (self.tmp / "vault")
        self.vault.mkdir()
        self.vault = self.vault.resolve()
        self.ollama = FakeOllama()
        self._saved = {k: getattr(config, k) for k in (
            "VAULT_PATH", "DB_PATH", "OLLAMA_HOST", "EMBED_DIM", "EMBED_BATCH",
            "EMBED_BATCH_SIZE", "EXTRA_ROOTS", "LOG_PATHS", "CHUNK_CHARS", "CHUNK_OVERLAP")}
        config.VAULT_PATH = self.vault
        config.DB_PATH = self.tmp / "state" / "index.db"
        config.OLLAMA_HOST = self.ollama.url
        config.EMBED_DIM = DIM
        config.EMBED_BATCH = False
        config.EXTRA_ROOTS = []
        config.LOG_PATHS = False
        os.environ["CORTEX_LOCK_DIR"] = str(self.tmp / "locks")
        embed.reset_identity_cache()
        gc.collect()
        self._warn = warnings.catch_warnings(record=True)
        self._warnings = self._warn.__enter__()
        warnings.simplefilter("always", ResourceWarning)

    def tearDown(self) -> None:
        gc.collect()
        self._warn.__exit__(None, None, None)
        leaks = [str(w.message) for w in self._warnings
                 if issubclass(w.category, ResourceWarning) and "unclosed database" in str(w.message)]
        for k, v in self._saved.items():
            setattr(config, k, v)
        os.environ.pop("CORTEX_LOCK_DIR", None)
        embed.reset_identity_cache()
        self.ollama.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertEqual(leaks, [], "test or code under test leaked sqlite connections")

    def note(self, rel: str, text: str) -> Path:
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p
