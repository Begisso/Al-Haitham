"""Page rendering scheduler for the GUI process.

* Pages are rendered in a pool of worker processes (see render_worker.py),
  most-important-first; requests for pages that scrolled out of view are
  dropped before they are sent.
* Results land in a byte-bounded LRU cache of QImages.
* Pages edited in memory (not yet synced to the workers' copy) are rendered
  in the GUI process one at a time from the event loop.
"""
from __future__ import annotations

import heapq
import itertools
import multiprocessing as mp
import os
import traceback
from collections import OrderedDict, deque
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage

from . import render_worker

TILE = 1024                  # tile edge in device pixels for very large pages
TILE_THRESHOLD = 3200 * 3200  # pages with more pixels than this are tiled


def to_qimage(w: int, h: int, stride: int, data: bytes) -> QImage:
    img = QImage(data, w, h, stride, QImage.Format.Format_RGB888)
    return img.convertToFormat(QImage.Format.Format_RGB32)


class RenderSource:
    """Everything needed to render the pages of one open document."""

    _ids = itertools.count(1)

    def __init__(self, kind: str, path: str | None, local_backend, password: str | None = None):
        self.id = next(self._ids)
        self.kind = kind
        self.password = password
        self.local = local_backend
        n = local_backend.page_count
        self.layout_version = 0
        self.page_ver = [0] * n
        self.worker_path = path
        self.worker_token = 0
        self.synced_layout = 0 if path else -1
        self.synced_page_ver = [0] * n
        self.sizes: list[tuple[float, float]] = local_backend.page_sizes()

    @property
    def page_count(self) -> int:
        return len(self.sizes)

    def page_id(self, page: int) -> tuple:
        return (self.id, self.layout_version, self.page_ver[page] if page < len(self.page_ver) else 0, page)

    def worker_can_render(self, page: int) -> bool:
        return (self.worker_path is not None and self.synced_layout == self.layout_version
                and page < len(self.synced_page_ver) and self.synced_page_ver[page] == self.page_ver[page])

    def touch_page(self, page: int) -> None:
        if 0 <= page < len(self.page_ver):
            self.page_ver[page] += 1
            self.sizes[page] = self.local.page_size(page)
            self.local.drop_cache(page)

    def touch_layout(self) -> None:
        self.layout_version += 1
        n = self.local.page_count
        self.page_ver = [0] * n
        self.sizes = self.local.page_sizes()
        self.local.drop_cache()

    def mark_synced(self, worker_path: str) -> None:
        self.worker_path = worker_path
        self.worker_token += 1
        self.synced_layout = self.layout_version
        self.synced_page_ver = list(self.page_ver)

    @property
    def dirty(self) -> bool:
        return not (self.synced_layout == self.layout_version and self.synced_page_ver == self.page_ver)


class ImageCache:
    def __init__(self, limit_bytes: int):
        self.limit = limit_bytes
        self.total = 0
        self.items: OrderedDict = OrderedDict()
        self.by_page: dict[tuple, set] = {}

    @staticmethod
    def _page_of(key):
        # key = (page_id..., scale, rotation, tile)
        return key[:4]

    def get(self, key):
        img = self.items.get(key)
        if img is not None:
            self.items.move_to_end(key)
        return img

    def put(self, key, img: QImage) -> None:
        old = self.items.pop(key, None)
        if old is not None:
            self.total -= old.sizeInBytes()
        self.items[key] = img
        self.total += img.sizeInBytes()
        self.by_page.setdefault(self._page_of(key), set()).add(key)
        while self.total > self.limit and len(self.items) > 1:
            k, v = self.items.popitem(last=False)
            self.total -= v.sizeInBytes()
            s = self.by_page.get(self._page_of(k))
            if s:
                s.discard(k)
                if not s:
                    self.by_page.pop(self._page_of(k), None)

    def best(self, page_id: tuple, rotation: int, scale: float):
        """Best whole-page image of this page at any scale (for instant previews)."""
        keys = self.by_page.get(page_id)
        if not keys:
            return None, 0.0
        best, best_scale, best_score = None, 0.0, None
        for k in keys:
            if k[5] != rotation or k[6] is not None:
                continue
            s = k[4]
            score = (0 if s >= scale else 1, abs(s - scale))
            if best_score is None or score < best_score:
                best, best_scale, best_score = self.items.get(k), s, score
        return best, best_scale

    def drop_source(self, src_id: int) -> None:
        for k in [k for k in self.items if k[0] == src_id]:
            self.total -= self.items.pop(k).sizeInBytes()
        for pk in [pk for pk in self.by_page if pk[0] == src_id]:
            self.by_page.pop(pk, None)


class RenderService(QObject):
    imageReady = Signal(object)              # cache key
    searchHits = Signal(int, object)         # token, [(page, [rects])]
    searchDone = Signal(int)
    _done = Signal(object, object)           # internal: key, QImage | Exception
    _searchDone = Signal(int, object, int)   # internal: token, hits | Exception, chunk id

    def __init__(self, cache_mb: int = 512, parent=None):
        super().__init__(parent)
        self.cache = ImageCache(cache_mb * 1024 * 1024)
        self._pool: ProcessPoolExecutor | None = None
        self._workers = 0
        self._pool_failed = False
        self._heap: list = []
        self._seq = itertools.count()
        self._reqs: dict = {}
        self._inflight: dict = {}
        self._local: deque = deque()
        self._local_timer = QTimer(self)
        self._local_timer.setSingleShot(True)
        self._local_timer.timeout.connect(self._process_local)
        self._done.connect(self._on_done, Qt.ConnectionType.QueuedConnection)
        self._searchDone.connect(self._on_search_chunk, Qt.ConnectionType.QueuedConnection)
        self._search_tokens = itertools.count(1)
        self._search_pending: dict[int, int] = {}
        self._local_search: dict[int, tuple] = {}
        self._search_timer = QTimer(self)
        self._search_timer.setInterval(0)
        self._search_timer.timeout.connect(self._local_search_step)

    # -- lifecycle ---------------------------------------------------------
    def start(self, workers: int | None = None) -> None:
        if self._pool or self._pool_failed:
            return
        if workers is None:
            workers = max(1, min(3, (os.cpu_count() or 2) - 1))
        try:
            self._pool = ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn"),
                                             initializer=render_worker.init_worker)
            self._workers = workers
            # Warm the workers up so the first page is fast.
            for _ in range(workers):
                self._pool.submit(render_worker.ping)
        except Exception:
            traceback.print_exc()
            self._pool = None
            self._pool_failed = True

    def shutdown(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None

    def restart_pool(self) -> None:
        """Stop the workers (releasing every file they hold open) and start fresh ones."""
        pool, self._pool = self._pool, None
        workers = self._workers or None
        if pool is not None:
            try:
                pool.shutdown(wait=True, cancel_futures=True)
            except Exception:
                pass
        for k in list(self._inflight):
            self._inflight.pop(k, None)
            if k in self._reqs:
                self._local.append(k)
        self._pool_failed = False
        self.start(workers)
        self._pump()

    @property
    def pool_ready(self) -> bool:
        return self._pool is not None

    # -- requests ----------------------------------------------------------
    @staticmethod
    def make_key(src: RenderSource, page: int, scale: float, rotation: int, tile=None):
        return src.page_id(page) + (round(scale, 3), rotation, tile)

    def request(self, src: RenderSource, page: int, scale: float, rotation: int = 0,
                tile=None, priority: float = 0.0, owner: str = "view"):
        key = self.make_key(src, page, scale, rotation, tile)
        if key in self.cache.items or key in self._inflight:
            return key
        if key in self._reqs:
            old = self._reqs[key]
            if priority < old[5]:
                self._reqs[key] = old[:5] + (priority, owner)
                heapq.heappush(self._heap, (priority, next(self._seq), key))
            return key
        clip = None
        if tile is not None:
            tx, ty = tile
            clip = (tx * TILE, ty * TILE, (tx + 1) * TILE, (ty + 1) * TILE)
        self._reqs[key] = (src, page, round(scale, 3), rotation, clip, priority, owner)
        heapq.heappush(self._heap, (priority, next(self._seq), key))
        self._pump()
        return key

    def retain(self, src_id: int, owner: str, keep) -> None:
        """Drop queued (not yet running) requests of a source/owner that `keep(key)` rejects."""
        for key in [k for k, r in self._reqs.items() if k[0] == src_id and r[6] == owner and k not in self._inflight]:
            if not keep(key):
                self._reqs.pop(key, None)
        self._local = deque(k for k in self._local if k in self._reqs)

    def forget_source(self, src: RenderSource) -> None:
        for key in [k for k in self._reqs if k[0] == src.id]:
            self._reqs.pop(key, None)
        self.cache.drop_source(src.id)

    def _pump(self) -> None:
        limit = max(2, self._workers * 2)
        while self._heap and (len(self._inflight) < limit or not self._pool):
            prio, _, key = heapq.heappop(self._heap)
            req = self._reqs.get(key)
            if req is None or key in self._inflight or req[5] != prio:
                continue
            src, page, scale, rotation, clip = req[:5]
            if self._pool and src.worker_can_render(page):
                try:
                    fut = self._pool.submit(render_worker.render, src.kind, src.worker_path, src.worker_token, src.password,
                                            page, scale, rotation, clip)
                except (BrokenProcessPool, RuntimeError):
                    self._pool_broken()
                    self._local.append(key)
                    continue
                self._inflight[key] = fut
                fut.add_done_callback(lambda f, k=key: self._future_done(k, f))
            else:
                if key not in self._local:
                    self._local.append(key)
        if self._local and not self._local_timer.isActive():
            self._local_timer.start(0)

    def _pool_broken(self) -> None:
        self._pool = None
        self._pool_failed = True
        for k in list(self._inflight):
            self._inflight.pop(k, None)
            if k in self._reqs:
                self._local.append(k)

    def _future_done(self, key, fut) -> None:  # runs in an executor thread
        try:
            w, h, stride, data = fut.result()
            self._done.emit(key, to_qimage(w, h, stride, data))
        except BrokenProcessPool as exc:
            self._done.emit(key, exc)
        except Exception as exc:
            self._done.emit(key, exc)

    def _on_done(self, key, result) -> None:
        self._inflight.pop(key, None)
        if isinstance(result, BrokenProcessPool):
            self._pool_broken()
            self._local.append(key)
        elif isinstance(result, Exception):
            # Retry once in-process (e.g. a worker could not open an encrypted copy).
            if key in self._reqs:
                self._local.append(key)
        else:
            self._reqs.pop(key, None)
            self.cache.put(key, result)
            self.imageReady.emit(key)
        self._pump()

    def _process_local(self) -> None:
        while self._local:
            key = self._local.popleft()
            req = self._reqs.pop(key, None)
            if req is None:
                continue
            src, page, scale, rotation, clip = req[:5]
            try:
                if page < src.local.page_count:
                    w, h, stride, data = src.local.render(page, scale, rotation, clip)
                    self.cache.put(key, to_qimage(w, h, stride, data))
                    self.imageReady.emit(key)
            except Exception:
                traceback.print_exc()
            break
        if self._local:
            self._local_timer.start(0)
        else:
            self._pump()

    def render_now(self, src: RenderSource, page: int, scale: float, rotation: int = 0) -> QImage:
        """Synchronous render in the GUI process (printing, exports)."""
        w, h, stride, data = src.local.render(page, scale, rotation, None)
        return to_qimage(w, h, stride, data)

    # -- search ------------------------------------------------------------
    def search(self, src: RenderSource, needle: str) -> int:
        token = next(self._search_tokens)
        n = src.page_count
        if self._pool and not src.dirty and src.worker_path:
            chunk = 16
            chunks = [list(range(i, min(n, i + chunk))) for i in range(0, n, chunk)]
            self._search_pending[token] = len(chunks)
            for ci, pages in enumerate(chunks):
                try:
                    fut = self._pool.submit(render_worker.search, src.kind, src.worker_path, src.worker_token, src.password,
                                            pages, needle)
                except Exception:
                    self._search_pending.pop(token, None)
                    return self._start_local_search(token, src, needle)
                fut.add_done_callback(lambda f, t=token, c=ci: self._search_future(t, f, c))
            if not chunks:
                self._search_pending.pop(token, None)
                QTimer.singleShot(0, lambda: self.searchDone.emit(token))
            return token
        return self._start_local_search(token, src, needle)

    def cancel_search(self, token: int) -> None:
        self._search_pending.pop(token, None)
        self._local_search.pop(token, None)

    def _search_future(self, token, fut, chunk_id) -> None:
        try:
            self._searchDone.emit(token, fut.result(), chunk_id)
        except Exception as exc:
            self._searchDone.emit(token, exc, chunk_id)

    def _on_search_chunk(self, token, hits, _chunk) -> None:
        if token not in self._search_pending:
            return
        if not isinstance(hits, Exception) and hits:
            self.searchHits.emit(token, hits)
        self._search_pending[token] -= 1
        if self._search_pending[token] <= 0:
            self._search_pending.pop(token, None)
            self.searchDone.emit(token)

    def _start_local_search(self, token, src, needle) -> int:
        self._local_search[token] = (src, needle, [0])
        if not self._search_timer.isActive():
            self._search_timer.start()
        return token

    def _local_search_step(self) -> None:
        if not self._local_search:
            self._search_timer.stop()
            return
        token = next(iter(self._local_search))
        src, needle, cursor = self._local_search[token]
        hits = []
        start = cursor[0]
        end = min(src.page_count, start + 4)
        for p in range(start, end):
            try:
                rects = src.local.search(p, needle)
            except Exception:
                rects = []
            if rects:
                hits.append((p, rects))
        cursor[0] = end
        if hits:
            self.searchHits.emit(token, hits)
        if end >= src.page_count:
            self._local_search.pop(token, None)
            self.searchDone.emit(token)
