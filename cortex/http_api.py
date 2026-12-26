# Modified 2026 by the RuralNative/cortex contributors (see NOTICE, CHANGELOG.md):
# bounded /note ranges, /outline, /index_status, /links, versioned writes (409).
# Original: Gustav-Proxi/cortex, Apache License 2.0.
"""Tiny local JSON HTTP API over the Cortex engine.

Run separately with explicit HTTP access on trusted loopback only. The
watcher never starts a listener. Reads and writes share the process profile.

Endpoints:
  GET  /health                  -> {ok, notes, chunks, version, capabilities, watcher}
  POST /search   {query,k}       -> [{path,heading,text,score}]
  POST /related  {path,k}        -> [{...}]
  GET  /note?path=...            -> {path, content}
  GET  /note?path=&start=&end=&max_chars=&version=  -> bounded range (see get_note_range)
  GET  /outline?path=&max_headings=&max_depth=      -> heading outline
  GET  /index_status?path=&limit=                   -> freshness report
  GET  /links?path=&folder=&limit=                  -> dry-run link check
  GET  /list?folder=&limit=      -> [paths]
  POST /write   {path,content,overwrite,expected_version} -> {path, action, bytes, version}
  POST /append  {path,content,expected_version}           -> {path, action, bytes, version}
  A stale expected_version gets HTTP 409 {error: "version_conflict", ...}.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from . import __version__, claude, config, embed, graphintel, index, links, memory, store, vault

# The local web UI ("Cortex Desktop", browser-served) lives here and is served
# same-origin with the API below, so the UI's fetches need no CORS relaxation.
WEBAPP_DIR = Path(__file__).resolve().parent.parent / "webapp"

def _semantic_edges(k: int, mn: float) -> list[dict]:
    config.require("semantic-graph")
    return [dict(source=a, target=b, score=score)
            for a, b, score in graphintel._semantic_pairs(k, mn)]


def _hits(hits):
    return [asdict(hit) for hit in hits]


def _search(query, k, *, hybrid=False):
    config.require("semantic")
    with closing(store.connect()) as db:
        vector = embed.embed_query(query)
        return store.search_hybrid(db, query, vector, k) if hybrid else store.search(db, vector, k)


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # keep the watcher log quiet
        pass

    # --- helpers -------------------------------------------------------------
    def _send(self, code: int, obj) -> None:
        body = json.dumps(obj, default=str, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        # No CORS headers: the only caller is the Obsidian plugin via Electron's
        # requestUrl() (not browser-origin-bound). Wildcard CORS on a loopback API
        # that can read AND write the vault would let any visited webpage reach it.
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length", "0"))
        memory.check("request", n, 8 * 1024 * 1024)
        if n <= 0:
            raise ValueError("invalid content length")
        memory.admit("request", n*32)
        raw = self.rfile.read(n)
        if len(raw) != n:
            raise ValueError("incomplete body")
        return raw

    def _read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("JSON required")
        obj = json.loads(self._body())
        if not isinstance(obj, dict):
            raise ValueError("expected object")
        return obj

    def _local(self):
        host = self.headers.get("Host", "").split(":")[0]
        origin = self.headers.get("Origin")
        return (host in {"127.0.0.1", "localhost"} and
                (not origin or origin == "http://" + self.headers["Host"]))

    # --- routes --------------------------------------------------------------
    def _request(self, handle):
        try:
            with memory.operation():
                handle()
        except memory.ResourceLimit as exc:
            self._send(503 if exc.retryable else 413, exc.to_dict())

    def do_GET(self):
        self._request(self._get)

    def _get(self):
        if not self._local():
            return self._send(403, {"error": "local requests only"})
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path == "/health":
                with closing(store.connect()) as db:
                    stats = store.stats(db)
                stats.pop("db", None)
                self._send(200, {"ok": True, **stats, "version": __version__,
                                 "capabilities": sorted(config.CAPABILITIES), "watcher": "unknown"})
            elif u.path == "/note":
                path = (q.get("path") or [""])[0]
                if any(k in q for k in ("start", "end", "max_chars", "version")):
                    self._send(200, vault.read_range(
                        path, int((q.get("start") or ["1"])[0]), int((q.get("end") or ["0"])[0]),
                        int((q.get("max_chars") or ["0"])[0]), (q.get("version") or [""])[0]))
                else:
                    self._send(200, vault.read_range(path))
            elif u.path == "/outline":
                self._send(200, vault.outline((q.get("path") or [""])[0],
                                              int((q.get("max_headings") or ["0"])[0]),
                                              int((q.get("max_depth") or ["0"])[0])))
            elif u.path == "/index_status":
                self._send(200, index.index_status((q.get("path") or [""])[0],
                                                   int((q.get("limit") or ["50"])[0])))
            elif u.path == "/links":
                self._send(200, links.check_links((q.get("path") or [""])[0] or None,
                                                  (q.get("folder") or [""])[0] or None,
                                                  int((q.get("limit") or ["200"])[0])))
            elif u.path == "/list":
                folder = (q.get("folder") or [""])[0] or None
                limit = int((q.get("limit") or ["0"])[0]) or None
                self._send(200, vault.list_notes(folder, limit))
            elif u.path == "/graph":
                self._send(200, vault.link_graph())
            elif u.path == "/semantic_graph":
                # Extra edges between notes that are semantically close but not
                # wiki-linked — surfaces hidden relations (top-k per note; cortex
                # scores are low 1/(1+L2) so rank, not an absolute cutoff, decides).
                k = int((q.get("k") or ["5"])[0])
                mn = float((q.get("min") or ["0"])[0])
                self._send(200, {"edges": _semantic_edges(k, mn)})
            elif u.path == "/graph_overview":
                self._send(200, graphintel.overview())
            elif u.path == "/graph_path":
                self._send(200, graphintel.shortest_path((q.get("a") or [""])[0], (q.get("b") or [""])[0]))
            elif u.path == "/graph_hubs":
                self._send(200, graphintel.hubs(int((q.get("k") or ["15"])[0])))
            elif u.path == "/graph_communities":
                self._send(200, graphintel.communities())
            elif u.path == "/graph_community_map":
                self._send(200, graphintel.node_communities())
            elif u.path == "/graph_external":
                # External files (code/PDFs under EXTRA_ROOTS) as constellation
                # nodes + their semantic edges. Empty unless extra roots are indexed.
                k = int((q.get("k") or ["4"])[0])
                self._send(200, graphintel.external_graph(k))
            elif u.path == "/graph_bridges":
                self._send(200, graphintel.bridges(int((q.get("k") or ["20"])[0]), float((q.get("min") or ["0"])[0])))
            elif u.path == "/graph_export":
                fmt = (q.get("fmt") or ["mermaid"])[0]
                self._send(200, {"format": fmt, "export": graphintel.export(fmt)})
            elif u.path == "/raw":
                self._serve_file(vault.resolve_readable((q.get("path") or [""])[0]))
            else:
                self._serve_static(u.path)
        except vault.VersionConflict as e:
            self._send(409, e.to_dict())
        except vault.BoundTooSmall as e:
            self._send(400, e.to_dict())
        except vault.VaultError as e:
            self._send(400, {"error": str(e)})
        except PermissionError:
            self._send(403, {"error": "capability denied"})
        except (ValueError, TypeError):
            self._send(400, {"error": "invalid request"})
        except (memory.ResourceLimit, MemoryError):
            raise
        except Exception:
            self._send(500, {"error": "operation failed"})

    def _serve_file(self, full) -> None:
        """Serve a file's raw bytes (images / PDFs) with its mime type. Loopback."""
        data = memory.read_bytes(full)
        ctype = mimetypes.guess_type(str(full))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype if ctype in {"image/jpeg", "image/png", "image/webp", "image/gif"} else "application/octet-stream")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve_static(self, urlpath: str) -> None:
        """Serve the local web UI from WEBAPP_DIR (loopback only). Path-safe:
        nothing outside WEBAPP_DIR is reachable; unknown routes fall back to
        index.html so the single-page app can own client-side routing."""
        if not WEBAPP_DIR.is_dir():
            return self._send(404, {"error": "web UI not installed"})
        rel = urlpath.lstrip("/") or "index.html"
        target = (WEBAPP_DIR / rel).resolve()
        if WEBAPP_DIR not in target.parents or not target.is_file():
            target = WEBAPP_DIR / "index.html"   # SPA fallback
            if not target.is_file():
                return self._send(404, {"error": "not found"})
        data = memory.read_bytes(target)
        ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        # Loopback dev server: never cache, so an edit shows up on a plain reload.
        self.send_header("Cache-Control", "no-store, max-age=0")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _attach(self, u) -> None:
        """Save a pasted/dropped binary (image) into the vault's attachments/."""
        if self.headers.get_content_type() not in {"application/octet-stream", "image/png", "image/jpeg", "application/pdf"}:
            raise ValueError("unsupported attachment")
        raw = self._body()
        name = (parse_qs(u.query).get("name") or ["paste.png"])[0]
        rel = "attachments/" + (Path(name).name or "paste.png")  # basename only
        self._send(200, vault.write_bytes(rel, raw))

    def do_POST(self):
        self._request(self._post)

    def _post(self):
        if not self._local():
            return self._send(403, {"error": "local requests only"})
        u = urlparse(self.path)
        try:
            if u.path in {"/write", "/append", "/attach"}:
                config.require("http-write")
            if u.path == "/attach":
                return self._attach(u)
            data = self._read_json()
            if u.path in {"/write", "/append"}:
                if not isinstance(data.get("content"), str) or not isinstance(data.get("overwrite", False), bool):
                    raise ValueError("invalid mutation")
                if not isinstance(data.get("expected_version", ""), str):
                    raise ValueError("invalid version")
                if not data.get("expected_version", "").strip():
                    data["expected_version"] = vault.ABSENT
            if u.path == "/search":
                query = (data.get("query") or "").strip()
                k = int(data.get("k", 8))
                if not query:
                    return self._send(400, {"error": "query required"})
                hits = _search(query, k)
                self._send(200, _hits(hits))
            elif u.path == "/hybrid":
                query = (data.get("query") or "").strip()
                k = int(data.get("k", 8))
                if not query:
                    return self._send(400, {"error": "query required"})
                hits = _search(query, k, hybrid=True)
                self._send(200, _hits(hits))
            elif u.path == "/ask":
                config.require("semantic", "generation", "network")
                query = (data.get("query") or "").strip()
                k = int(data.get("k", 6))
                if not query:
                    return self._send(400, {"error": "query required"})
                claude_bin = claude.find_claude()
                if not claude_bin:
                    return self._send(200, {"answer": None, "sources": [],
                        "error": "Ask is unavailable. Check CORTEX_CLAUDE_BIN and provider costs."})
                hits = _search(query, k, hybrid=True)
                ctx = "\n\n".join(
                    f"[{i+1}] {h.path}" + (f" › {h.heading}" if h.heading else "") + f"\n{h.text}"
                    for i, h in enumerate(hits)) or "(no relevant notes found)"
                system = ("You are Cortex, a concise second-brain over the user's markdown vault. "
                          "Answer from the provided notes only; never invent facts; cite sources as [n].")
                try:
                    ans = claude.answer(query, ctx, system=system, model=config.CLAUDE_MODEL, claude_bin=claude_bin)
                    self._send(200, {"answer": ans, "model": f"claude · {config.CLAUDE_MODEL}", "sources": _hits(hits)})
                except claude.ClaudeError:
                    self._send(200, {"answer": None, "sources": _hits(hits), "error": "generation failed"})
            elif u.path == "/related":
                config.require("semantic")
                path = data.get("path") or ""
                k = int(data.get("k", 8))
                text = vault.read_any(path)
                hits = [
                    h for h in _search(text[:4000], k + 6)
                    if h.path != path
                ]
                self._send(200, _hits(hits[:k]))
            elif u.path == "/write":
                path = data.get("path") or ""
                content = data.get("content", "")
                overwrite = data.get("overwrite", data["expected_version"] != vault.ABSENT)
                self._send(200, vault.write_note(path, content, overwrite,
                                                 data.get("expected_version") or ""))
            elif u.path == "/append":
                path = data.get("path") or ""
                content = data.get("content", "")
                self._send(200, vault.append_note(path, content,
                                                  data.get("expected_version") or ""))
            else:
                self._send(404, {"error": "not found"})
        except vault.VersionConflict as e:
            self._send(409, e.to_dict())
        except vault.VaultError as e:
            self._send(400, {"error": str(e)})
        except PermissionError:
            self._send(403, {"error": "capability denied"})
        except (ValueError, TypeError):
            self._send(400, {"error": "invalid request"})
        except (memory.ResourceLimit, MemoryError):
            raise
        except Exception:
            self._send(500, {"error": "operation failed"})


class _Server(ThreadingHTTPServer):
    """Bound workers before ThreadingMixIn creates a thread for a socket."""
    request_queue_size = 8

    def __init__(self, *args):
        self.slots = threading.BoundedSemaphore(memory.WORKERS)
        super().__init__(*args)

    def process_request(self, request, client_address):
        request.settimeout(15)
        if not self.slots.acquire(blocking=False):
            try:
                body = json.dumps(memory.ResourceLimit("concurrency", retryable=True).to_dict()).encode()
                request.settimeout(.25)
                request.sendall(b"HTTP/1.0 503 Busy\r\nContent-Type: application/json\r\n"
                                b"Connection: close\r\n\r\n" + body)
            except OSError:
                pass
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def make_server(port: int | None = None) -> ThreadingHTTPServer:
    config.require("http")
    return _Server(("127.0.0.1", config.HTTP_API_PORT if port is None else port), _Handler)


def serve(port: int | None = None) -> None:
    srv = make_server(port)
    print(f"cortex http api on http://127.0.0.1:{srv.server_address[1]}")
    with srv:
        srv.serve_forever()


def start_in_thread(port: int | None = None) -> ThreadingHTTPServer:
    """Run the API in a daemon thread (used by the watcher). Returns the server."""
    srv = make_server(port)
    threading.Thread(target=srv.serve_forever, daemon=True, name="cortex-http").start()
    return srv


def main() -> int:
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
