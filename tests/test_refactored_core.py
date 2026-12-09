"""Integration tests for the refactored core modules.

Covers:
- utils/paths.py  : path resolver helpers (assets + cache dirs)
- cache_manager.py: DiskCacheManager (put/get, LRU eviction)
- audio/equalizer.py: compute_auto_preamp anti-clipping safety
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from utils.paths import (
    assets_dir,
    cache_root,
    covers_cache_dir,
    data_root,
    package_root,
    set_data_dir,
)
from cache_manager import DiskCacheManager
from audio.equalizer import (
    DEFAULT_HEADROOM_DB,
    NUM_BANDS,
    compute_auto_preamp,
    estimate_peak_gain_db,
)


# ---------------------------------------------------------------------------
# 1. Path resolvers (utils/paths.py)
# ---------------------------------------------------------------------------


class TestPathResolvers:
    """Verify get_assets_path / get_cache_dir return valid, existing Paths."""

    def test_package_root_returns_valid_path(self) -> None:
        root = package_root()
        assert isinstance(root, Path)
        assert root.is_absolute()
        assert root.exists()
        assert root.is_dir()

    def test_assets_dir_returns_existing_path(self) -> None:
        path = assets_dir()
        assert isinstance(path, Path), "assets_dir() must return a Path object"
        assert path.is_absolute(), "assets_dir() must be absolute"
        assert path.exists(), "assets/ directory must exist"
        assert path.is_dir(), "assets_dir() must point to a directory"

    def test_assets_dir_contains_style_qss(self) -> None:
        assets = assets_dir()
        style_qss = assets / "style.qss"
        assert style_qss.exists(), "Expected bundled asset style.qss to be present"

    def test_cache_root_returns_existing_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            set_data_dir(tmp)
            try:
                path = cache_root()
                assert isinstance(path, Path), "cache_root() must return a Path object"
                assert path.is_absolute(), "cache_root() must be absolute"
                assert path.exists(), "cache_root() must create the dir if absent"
                assert path.is_dir(), "cache_root() must point to a directory"
            finally:
                set_data_dir(None)

    def test_covers_cache_dir_returns_existing_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            set_data_dir(tmp)
            try:
                path = covers_cache_dir()
                assert isinstance(path, Path), "covers_cache_dir() must return a Path"
                assert path.is_absolute(), "covers_cache_dir() must be absolute"
                assert path.exists(), "covers_cache_dir() must create the dir"
                assert path.is_dir()
                assert path.name == "covers", "covers cache dir must be named 'covers'"
            finally:
                set_data_dir(None)

    def test_data_root_no_errors_on_repeated_calls(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            set_data_dir(tmp)
            try:
                first = data_root()
                second = data_root()
                assert first == second, "Repeated data_root() calls must be idempotent"
                for _ in range(5):
                    p = data_root()
                    assert p.exists()
            finally:
                set_data_dir(None)

    def test_path_resolvers_dont_throw_without_env(self) -> None:
        set_data_dir(None)
        try:
            a = assets_dir()
            assert isinstance(a, Path)
            c = covers_cache_dir()
            assert isinstance(c, Path)
        except Exception as exc:
            pytest.fail(f"Path resolvers raised unexpectedly: {exc!r}")


# ---------------------------------------------------------------------------
# 2. Cache Manager (cache_manager.py)
# ---------------------------------------------------------------------------


class TestDiskCacheManager:
    """Verify put/get and LRU size-pruning behaviour."""

    @pytest.fixture
    def tmp_cache_dir(self, tmp_path: Path) -> Path:
        return tmp_path / "covers-cache"

    @staticmethod
    def _dummy_bytes(size: int, seed: int = 0) -> bytes:
        """Return a reproducible blob of ``size`` bytes."""
        base = bytes(range(256))
        return (base * ((size // 256) + 1))[size:]

    def test_put_and_get_roundtrip(self, tmp_cache_dir: Path) -> None:
        cache = DiskCacheManager(tmp_cache_dir, max_bytes=1024 * 1024, ttl_seconds=None)
        payload = self._dummy_bytes(1024, seed=42)
        identifier = "https://example.com/cover/test.jpg"

        result_path = cache.put(identifier, payload, auto_prune=False)
        assert result_path is not None, "put() must return the written path"
        assert result_path.exists(), "put() must have created a file"

        retrieved = cache.get(identifier)
        assert retrieved is not None, "get() must hit on a freshly stored entry"
        assert retrieved == payload, "Retrieved bytes must match the original exactly"

    def test_get_miss_returns_none(self, tmp_cache_dir: Path) -> None:
        cache = DiskCacheManager(tmp_cache_dir, max_bytes=1024 * 1024, ttl_seconds=None)
        assert cache.get("no-such-key") is None

    def test_empty_payload_refused(self, tmp_cache_dir: Path) -> None:
        cache = DiskCacheManager(tmp_cache_dir, max_bytes=1024 * 1024)
        assert cache.put("empty", b"", auto_prune=False) is None
        assert not cache.has("empty")

    def test_has_detects_entry_without_reading(self, tmp_cache_dir: Path) -> None:
        cache = DiskCacheManager(tmp_cache_dir, max_bytes=1024 * 1024, ttl_seconds=None)
        cache.put("k1", b"hello world", auto_prune=False)
        assert cache.has("k1")
        assert not cache.has("k2")

    def test_lru_pruning_evicts_oldest_first(self, tmp_cache_dir: Path) -> None:
        """Write files until max_bytes is exceeded and confirm the oldest gets removed."""
        blob_size = 1024  # 1 KiB each
        max_bytes = 5 * blob_size  # room for ~5 (target ratio 0.9 means 4-5 actually kept)

        cache = DiskCacheManager(
            tmp_cache_dir,
            max_bytes=max_bytes,
            ttl_seconds=None,
            target_ratio=0.9,
            suffix=".img",
        )

        entries: list[tuple[str, bytes]] = []
        for i in range(10):
            key = f"image-{i}"
            data = bytes([i & 0xFF]) * blob_size
            cache.put(key, data, auto_prune=False)
            entries.append((key, data))
            time.sleep(0.02)

        first_key, _ = entries[0]
        last_key, _ = entries[-1]

        assert cache.has(first_key), "Before prune: first entry should still exist"
        assert cache.has(last_key), "Before prune: last entry should still exist"

        result = cache.prune()

        assert result.removed_files > 0, "prune() should have removed at least one file"
        assert result.evicted_files > 0, "prune() should have evicted LRU entries (not just expired)"
        assert result.remaining_bytes <= max_bytes, "Remaining bytes must be under the ceiling"

        newest_path = cache.path_for(last_key)
        oldest_path = cache.path_for(first_key)

        assert not oldest_path.exists(), (
            f"LRU prune should remove the oldest entry {first_key!r}; "
            f"remaining={[e.path.name for e in cache.entries()]}"
        )
        assert newest_path.exists(), f"The newest entry {last_key!r} must survive pruning"

    def test_lru_touch_promotes_entry(self, tmp_cache_dir: Path) -> None:
        """A `get` on the oldest entry should prevent it from being pruned next."""
        blob_size = 1024
        cache = DiskCacheManager(
            tmp_cache_dir,
            max_bytes=3 * blob_size,
            ttl_seconds=None,
            target_ratio=0.9,
        )

        for i in range(3):
            cache.put(f"k{i}", bytes([i]) * blob_size, auto_prune=False)
            time.sleep(0.02)

        cache.get("k0")  # bump mtime of k0 so it is no longer the oldest

        cache.put("k3", bytes([3]) * blob_size, auto_prune=False)
        cache.prune()

        assert cache.has("k0"), "k0 was touched and must survive"
        assert cache.has("k3"), "k3 is newest and must survive"
        remaining = {e.path.stem for e in cache.entries()}
        assert "k1" not in remaining or "k2" not in remaining, (
            "One of the untouched middle entries must have been evicted"
        )

    def test_clear_removes_everything(self, tmp_cache_dir: Path) -> None:
        cache = DiskCacheManager(tmp_cache_dir, max_bytes=10 * 1024, ttl_seconds=None)
        for i in range(5):
            cache.put(f"c{i}", bytes([i]) * 128, auto_prune=False)
        assert len(cache.entries()) == 5

        removed = cache.clear()
        assert removed == 5
        assert len(cache.entries()) == 0
        assert cache.total_bytes() == 0


# ---------------------------------------------------------------------------
# 3. Equalizer anti-clipping (audio/equalizer.py)
# ---------------------------------------------------------------------------


class TestEqualizerAntiClipping:
    """Verify compute_auto_preamp attenuates boosted curves below 0 dB."""

    def test_flat_curve_needs_no_preamp(self) -> None:
        flat = [0.0] * NUM_BANDS
        preamp = compute_auto_preamp(flat)
        assert preamp == 0.0, "A flat curve should have zero auto-preamp"

    def test_all_cuts_needs_no_preamp(self) -> None:
        cuts = [-12.0, -8.0, -5.0, -3.0, 0.0, -2.0, -4.0, -6.0, -9.0, -15.0]
        preamp = compute_auto_preamp(cuts)
        assert preamp == 0.0, "Only cuts must never trigger attenuation"

    def test_small_boost_has_mild_preamp(self) -> None:
        mild = [3.0, 2.0, 1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        preamp = compute_auto_preamp(mild)
        assert preamp < 0.0, "Any boost must be met with a negative preamp"
        assert preamp > -(DEFAULT_HEADROOM_DB + 5.0), "Mild boost only needs mild attenuation"

    def test_high_gain_multiple_bands_preamp_below_zero(self) -> None:
        """Requirement: +12 dB on several bands => preamp < 0 dB to avoid distortion."""
        high_gains = [+12.0, +12.0, +12.0, +6.0, 0.0, 0.0, +6.0, +12.0, +12.0, +12.0]
        preamp = compute_auto_preamp(high_gains)

        assert isinstance(preamp, float)
        assert preamp < 0.0, (
            f"Auto preamp must be negative with many +12 dB bands, got {preamp:.2f} dB"
        )

        peak = estimate_peak_gain_db(high_gains)
        assert peak > 0.0, "Estimated peak must be positive when bands are boosted"
        assert peak > 15.0, (
            f"Estimated peak for many +12 dB bands should be high, got {peak:.2f} dB"
        )
        assert -(preamp + DEFAULT_HEADROOM_DB) <= peak + 1.0, (
            "Preamp should roughly cancel the estimated peak (within 1 dB tolerance)"
        )

        assert preamp <= -(15.0 + DEFAULT_HEADROOM_DB) or preamp == -20.0, (
            f"Preamp must apply significant attenuation for high boost, got {preamp:.2f} dB"
        )

        restored = preamp + peak
        if preamp > -20.0:
            assert restored <= DEFAULT_HEADROOM_DB + 1e-9, (
                f"Peak + preamp must sit within the headroom when floor not hit: "
                f"peak={peak:.2f} dB, preamp={preamp:.2f} dB => sum={restored:.2f} dB"
            )
        else:
            assert restored < peak, (
                f"Even when floor is hit, preamp must still reduce the net peak: "
                f"before={peak:.2f} dB, after floor-limited preamp={restored:.2f} dB"
            )

    def test_extreme_boost_is_clamped_to_floor(self) -> None:
        extreme = [+20.0] * NUM_BANDS
        preamp = compute_auto_preamp(extreme)
        assert preamp < 0.0
        assert preamp >= -20.0, "Preamp must not go below the default floor of -20 dB"

    def test_estimate_peak_gain_considers_neighbours(self) -> None:
        isolated = [0.0, 0.0, 0.0, 0.0, +6.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        adjacent = [0.0, 0.0, 0.0, +6.0, +6.0, +6.0, 0.0, 0.0, 0.0, 0.0]
        assert estimate_peak_gain_db(adjacent) > estimate_peak_gain_db(isolated), (
            "Three adjacent +6 dB bands must estimate a higher peak than "
            "one isolated +6 dB band (adjacent coupling)"
        )

    def test_custom_headroom_is_respected(self) -> None:
        gains = [+10.0] * 4 + [0.0] * 6
        default_preamp = compute_auto_preamp(gains)
        extra_headroom_preamp = compute_auto_preamp(gains, headroom_db=5.0)
        assert extra_headroom_preamp < default_preamp, (
            "Increasing headroom must make the auto-preamp more negative"
        )
