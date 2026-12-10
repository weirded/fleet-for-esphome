"""Regression tests for GitHub #335 — disk-quota sweep walked the tree too often.

Pre-fix, every post-job sweep did 3+ full walks of ``/esphome-versions``
(``enforce_quota`` re-walked before/after every eviction, then
``_run_disk_quota_sweep`` walked again just to log the total), and walks
from the sampler + each slot's sweep ran concurrently. The walk is
CPU-bound pure Python, so concurrent walkers fought over the GIL: on a
~800 K-file tree one walk took 6 s alone but 80 s with three in flight,
parking each worker slot ~4 min between jobs.

Covers:

1. ``enforce_quota`` walks exactly once, with or without evictions, and
   reports post-eviction usage that matches a real re-walk.
2. ``compute_usage`` calls are serialised across threads.
3. ``_run_disk_quota_sweep`` skips the walk when a fresh, complete sample
   is well under quota; walks otherwise; never walks just to log.

PY-10 ``_logic`` suffix: pure-logic over synthetic trees.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

# client.py reads SERVER_URL / SERVER_TOKEN at import time.
os.environ.setdefault("SERVER_URL", "http://127.0.0.1:1")
os.environ.setdefault("SERVER_TOKEN", "test-token")

import disk_quota  # noqa: E402
from disk_quota import PinnedSet, compute_usage, enforce_quota  # noqa: E402


def _blob(path: Path, size: int, mtime: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x00" * size)
    if mtime is not None:
        os.utime(path.parent, (mtime, mtime))


def _tree(base: Path) -> None:
    """Two venvs, three target caches, one slot target, one pio-slot."""
    now = time.time()
    for i, ver in enumerate(("2026.1.0", "2026.2.0")):
        (base / ver / "bin").mkdir(parents=True)
        (base / ver / "bin" / "esphome").write_bytes(b"")
        _blob(base / ver / "lib" / "pad", 1000)
        os.utime(base / ver, (now - 1000 + i, now - 1000 + i))
    for i, stem in enumerate(("a", "b", "c")):
        _blob(base / "cache" / stem / "blob", 500, mtime=now - 500 + i)
    _blob(base / "slots" / "1" / "a" / "blob", 200)
    _blob(base / "pio-slot-1" / "blob", 300, mtime=now)


class _WalkCounter:
    """Wraps the real ``compute_usage`` and counts calls."""

    def __init__(self) -> None:
        self.calls = 0
        self._real = disk_quota.compute_usage

    def __call__(self, *args, **kwargs):
        self.calls += 1
        return self._real(*args, **kwargs)


# ---------------------------------------------------------------------------
# 1. enforce_quota: one walk, accurate usage
# ---------------------------------------------------------------------------


def test_enforce_quota_walks_once_when_under_quota(tmp_path: Path) -> None:
    _tree(tmp_path)
    counter = _WalkCounter()
    with patch.object(disk_quota, "compute_usage", counter):
        result = enforce_quota(tmp_path, quota_bytes=10**9, pinned=PinnedSet())
    assert counter.calls == 1
    assert result.freed_bytes == 0
    assert result.usage_bytes == compute_usage(tmp_path).total_bytes


def test_enforce_quota_walks_once_while_evicting(tmp_path: Path) -> None:
    _tree(tmp_path)
    counter = _WalkCounter()
    # Forces venv collapse + several target evictions.
    with patch.object(disk_quota, "compute_usage", counter):
        result = enforce_quota(tmp_path, quota_bytes=1500, pinned=PinnedSet())
    assert counter.calls == 1
    assert result.venvs_evicted == 1
    assert result.targets_evicted >= 1
    # Derived figure must match what a fresh walk sees.
    assert result.usage_bytes == compute_usage(tmp_path).total_bytes
    assert result.usage_bytes <= 1500


def test_enforce_quota_pinned_only_warns_with_derived_usage(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    _tree(tmp_path)
    pinned = PinnedSet(
        venv_versions={"2026.1.0", "2026.2.0"},
        target_stems={"a", "b", "c"},
        slot_ids={1},
    )
    counter = _WalkCounter()
    with patch.object(disk_quota, "compute_usage", counter), \
            caplog.at_level(logging.WARNING, logger="disk_quota"):
        result = enforce_quota(tmp_path, quota_bytes=10, pinned=pinned)
    assert counter.calls == 1
    assert result.freed_bytes == 0
    assert "only pinned items remain" in caplog.text
    assert str(result.usage_bytes) in caplog.text


# ---------------------------------------------------------------------------
# 2. compute_usage is serialised
# ---------------------------------------------------------------------------


def test_compute_usage_serialises_concurrent_walkers(tmp_path: Path) -> None:
    active = 0
    peak = 0
    guard = threading.Lock()
    real = disk_quota._compute_usage_locked

    def slow(base, deadline_s):
        nonlocal active, peak
        with guard:
            active += 1
            peak = max(peak, active)
        time.sleep(0.05)
        with guard:
            active -= 1
        return real(base, deadline_s)

    with patch.object(disk_quota, "_compute_usage_locked", slow):
        threads = [
            threading.Thread(target=compute_usage, args=(tmp_path,)) for _ in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert peak == 1


def test_deadline_starts_after_lock_acquired(tmp_path: Path) -> None:
    """Queueing behind another walker must not eat the sampler's budget."""
    _tree(tmp_path)
    with disk_quota._walk_lock:
        result: dict = {}
        t = threading.Thread(
            target=lambda: result.setdefault("u", compute_usage(tmp_path, deadline_s=5.0)),
        )
        t.start()
        time.sleep(0.2)  # waiter is queued on the lock
    t.join()
    assert result["u"].truncated is False


# ---------------------------------------------------------------------------
# 3. _run_disk_quota_sweep: skip when well under quota, never walk to log
# ---------------------------------------------------------------------------


@pytest.fixture
def client_mod(tmp_path: Path):
    import client as mod  # noqa: PLC0415

    _tree(tmp_path)
    with patch.object(mod, "_ESPHOME_VERSIONS_DIR", str(tmp_path)), \
            patch("version_manager.read_server_active_versions", return_value=set()):
        prev_quota = mod._get_current_disk_quota_bytes()
        yield mod
        mod._set_current_disk_quota_bytes(prev_quota)
        mod._record_disk_usage_sample(total_bytes=0, truncated=True)


def _sweep(mod, caplog, **kwargs) -> tuple[int, str]:
    counter = _WalkCounter()
    caplog.clear()
    with patch.object(disk_quota, "compute_usage", counter), \
            caplog.at_level(logging.INFO):
        mod._run_disk_quota_sweep(label="post-job", **kwargs)
    return counter.calls, caplog.text


def test_sweep_skips_walk_with_fresh_sample_well_under_quota(client_mod, caplog) -> None:
    client_mod._set_current_disk_quota_bytes(100_000)
    client_mod._record_disk_usage_sample(total_bytes=30_000, truncated=False)
    calls, text = _sweep(client_mod, caplog)
    assert calls == 0
    assert "(sampled)" in text


def test_sweep_walks_when_sample_truncated(client_mod, caplog) -> None:
    client_mod._set_current_disk_quota_bytes(100_000)
    client_mod._record_disk_usage_sample(total_bytes=30_000, truncated=True)
    calls, text = _sweep(client_mod, caplog)
    assert calls == 1
    assert "(measured)" in text


def test_sweep_walks_when_sample_stale(client_mod, caplog) -> None:
    client_mod._set_current_disk_quota_bytes(100_000)
    client_mod._record_disk_usage_sample(total_bytes=30_000, truncated=False)
    client_mod._disk_usage_sample_at = (
        time.monotonic() - client_mod.DISK_QUOTA_SWEEP_SAMPLE_MAX_AGE_S - 1
    )
    calls, _ = _sweep(client_mod, caplog)
    assert calls == 1


def test_sweep_walks_and_evicts_when_sample_near_quota(client_mod, caplog) -> None:
    client_mod._set_current_disk_quota_bytes(1500)
    client_mod._record_disk_usage_sample(total_bytes=1400, truncated=False)
    calls, text = _sweep(client_mod, caplog)
    assert calls == 1  # exactly one walk: no extra walk for the log line
    assert "stale venv" in text


def test_startup_sweep_always_walks(client_mod, caplog) -> None:
    client_mod._set_current_disk_quota_bytes(100_000)
    client_mod._record_disk_usage_sample(total_bytes=30_000, truncated=False)
    calls, _ = _sweep(client_mod, caplog, prune_orphans_first=True)
    assert calls == 1
