# Modified 2026 by the RuralNative/cortex contributors (see NOTICE, CHANGELOG.md):
# per-file outcomes, per-batch model identity, privacy-safe logs.
# Original: Gustav-Proxi/cortex, Apache License 2.0.
"""File watcher — keeps the index in sync as you edit the vault.

Debounces rapid saves (Obsidian writes a file several times in a burst) and
re-embeds only the touched note. Deleted notes are pruned. This is the "sync"
layer: the vector index trails the vault by a couple of seconds, no manual
rebuilds.

  python -m cortex.watch
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

from . import config, index, memory, store
from contextlib import closing


class _Handler(FileSystemEventHandler):
    def __init__(self, debounce: float = 2.0):
        self.debounce = debounce
        self._pending: dict[str, float] = {}
        self._lock = threading.Lock()
        self._attempts = {}
        self.reconcile = False

    def dispatch(self, event):
        # A transient DB error inside a handler must never escape the watchdog
        # dispatch thread — that would kill the observer and silently stop ALL
        # sync (the index goes stale while /health still says ok). Catch
        # everything, log it, keep watching.
        try:
            super().dispatch(event)
        except Exception as e:
            self.reconcile = True
            if isinstance(e, memory.ResourceLimit):
                print("! watcher resource_limit; check index status and retry")
                return
            print(f"! watch error: {type(e).__name__}"
                  + (f" on {getattr(event, 'src_path', '?')}" if config.LOG_PATHS else ""))

    def _touch(self, src: str) -> None:
        if not src.lower().endswith(".md"):
            return
        with self._lock:
            if src not in self._pending and len(self._pending) >= 1024:
                self.reconcile = True
                return
            self._pending[src] = time.monotonic()
            self._attempts.pop(src, None)

    def _prune(self, src_path: str) -> None:
        """Drop a note's chunks from the index (on delete, or the OLD path of a
        move/rename). Opens its own short-lived connection — this runs on the
        watchdog dispatch thread, not the flush loop."""
        if not src_path.lower().endswith(".md"):
            return
        # An os.replace (our atomic write) makes macOS FSEvents emit a spurious
        # deleted(note.md) even though the note is still on disk under a new
        # inode. Only prune paths that are ACTUALLY gone, never a live note — a
        # real delete or the old side of a rename leaves the path absent, so
        # those still prune correctly.
        if Path(src_path).exists():
            return
        try:
            rel = str(Path(src_path).relative_to(config.VAULT_PATH))
        except ValueError:
            return
        with memory.operation(), closing(store.connect()) as db:
            index.prune_missing(db, rel)

    def on_modified(self, event):
        if not event.is_directory:
            self._touch(event.src_path)

    def on_created(self, event):
        if not event.is_directory:
            self._touch(event.src_path)

    def on_moved(self, event):
        # A rename/move is one event: prune the OLD path (else its chunks orphan
        # in the index until the next full reconcile) and re-index the NEW one.
        # An atomic write arrives here too (tmp -> note.md); the tmp src isn't
        # *.md so _prune skips it, and the dest gets re-indexed as normal.
        if event.is_directory:
            self.reconcile = True
            return
        self._prune(event.src_path)
        self._touch(event.dest_path)

    def on_deleted(self, event):
        if event.is_directory:
            self.reconcile = True
        else:
            self._prune(event.src_path)

    def flush_once(self):
        with self._lock:
            now = time.monotonic()
            ready = [p for p, ts in self._pending.items() if now-ts >= self.debounce][:64]
            for p in ready:
                del self._pending[p]
        if not ready:
            return
        failed = set(ready)
        try:
            with memory.operation(), closing(store.connect()) as db:
                identity = index.watcher_identity(db)
                for src in ready:
                    result = index.index_file_report(db, Path(src), identity=identity)
                    if result.status == index.MISSING:
                        index.prune_missing(db, index.path_id(Path(src)))
                    if result.status not in (index.FAILED, index.CHANGED):
                        failed.remove(src)
        except Exception as exc:
            print(f"! watcher batch: {index._short_error(exc)}")
        with self._lock:
            for src in ready:
                if src in self._pending:
                    continue
                n = self._attempts.pop(src, 0)
                if src in failed:
                    if len(self._pending) >= 1024:
                        self.reconcile = True
                    elif n < 2:
                        self._pending[src] = time.monotonic()
                        self._attempts[src] = n+1
                    else:
                        print("! watcher retries exhausted; run index build")


def main() -> int:
    if config.INDEX_READ_ONLY:
        raise RuntimeError("only the index owner can watch a shared index")
    if "semantic" in config.CAPABILITIES:
        config.require("semantic-watch")
    handler = _Handler()
    obs = Observer()
    obs.schedule(handler, str(config.VAULT_PATH), recursive=True)
    obs.start()
    try:
        handler.reconcile = True
        print("watching vault (Ctrl-C to stop)")
        while obs.is_alive():
            if handler.reconcile:
                handler.reconcile = False
                try:
                    with memory.operation(), closing(store.connect()) as db:
                        if not index._build(db, False, True, True, background=True)["complete"]:
                            print("! incomplete reconciliation")
                except Exception as exc:
                    print(f"! reconciliation: {index._short_error(exc)}")
            handler.flush_once()
            time.sleep(1)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        obs.stop()
        obs.join()


if __name__ == "__main__":
    raise SystemExit(main())
