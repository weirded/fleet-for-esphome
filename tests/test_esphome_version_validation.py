"""GHSA-wmf3-9rgh-h3vf — ESPHome version strings are never paths.

A version string is joined onto the worker's ``esphome-versions`` dir by
``VersionManager._venv_path`` and the result is ``rmtree``'d on (re)install
and eviction. These tests pin the two independent defences: the strict
pattern (``helpers.is_valid_esphome_version``, used at the API boundary,
tested in ``test_ui_api.py``) and the manager's own refusal to touch
anything that is not a plain version directly inside its base dir.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

import helpers
import version_manager
from version_manager import VersionManager, is_valid_esphome_version

BAD = [
    "",
    " ",
    "..",
    ".",
    "../x",
    "../../x",
    "../../../../config",
    "/",
    "/etc",
    "/etc/passwd",
    "2026.3.1/..",
    "2026.3.1/x",
    "2026.3.1/",
    "x/2026.3.1",
    "..\\x",
    "2026.3.1\\x",
    "2026.3.1\x00",
    "\x002026.3.1",
    "2026.3.1\x00/../x",
    "2026.3.1\n",
    "2026.3.1\r\n",
    " 2026.3.1",
    "2026.3.1 ",
    "2026.3",
    "2026",
    "latest",
    "v1",
    "2026.3.1;rm -rf /",
    "2026.3.1$(id)",
    "2026.3.1-evil",
    "２０２６.3.1",  # full-width digits
    "2026.3.1" + "0" * 100,
    None,
    7,
    b"2026.3.1",
    ["2026.3.1"],
]

GOOD = [
    "2026.3.1",
    "2026.10.2",
    "2026.11.2",
    "2024.12.0",
    "2026.4.0b2",
    "2026.4.0a1",
    "2026.4.0rc1",
    "2026.5.0dev20260301",
    "2026.5.0.dev0",
    "2026.5.0-dev",
    "1.20.0",
    "1.19.0b7",
]


@pytest.mark.parametrize("version", BAD)
def test_validator_rejects(version):
    assert is_valid_esphome_version(version) is False
    assert helpers.is_valid_esphome_version(version) is False


@pytest.mark.parametrize("version", GOOD)
def test_validator_accepts(version):
    assert is_valid_esphome_version(version) is True
    assert helpers.is_valid_esphome_version(version) is True


def test_server_and_worker_patterns_are_identical():
    """``helpers.py`` (server) and ``version_manager.py`` (worker) carry the
    same pattern; the worker enforces it independently of the server."""
    assert helpers.ESPHOME_VERSION_PATTERN == version_manager.ESPHOME_VERSION_PATTERN


def test_validator_accepts_every_pypi_style_release_shape():
    """Everything PyPI has published for esphome (calver + legacy 1.x, with
    a/b/rc suffixes) must install, so the UI's version list keeps working."""
    for v in ["1.10.1", "1.11.0b3", "2021.12.0", "2022.1.0b1", "2023.5.0", "2026.7.3", "2026.10.0rc2"]:
        assert is_valid_esphome_version(v), v


# ---------------------------------------------------------------------------
# VersionManager refuses before touching the filesystem
# ---------------------------------------------------------------------------

def _victim(tmp_path: Path) -> Path:
    """A directory *outside* the versions dir that must survive every test."""
    victim = tmp_path / "config"
    victim.mkdir()
    (victim / "secrets.yaml").write_text("wifi: hunter2\n")
    return victim


def _vm(tmp_path: Path) -> VersionManager:
    base = tmp_path / "versions"
    return VersionManager(versions_base=base, max_versions=3)


def _assert_victim_intact(victim: Path) -> None:
    assert (victim / "secrets.yaml").read_text() == "wifi: hunter2\n"


@pytest.mark.parametrize(
    "bad",
    [b for b in BAD if isinstance(b, str)],
)
def test_ensure_version_rejects_before_any_install_or_delete(tmp_path, bad):
    victim = _victim(tmp_path)
    vm = _vm(tmp_path)
    with patch.object(vm, "_install") as install, patch("shutil.rmtree") as rmtree:
        with pytest.raises(ValueError):
            vm.ensure_version(bad)
    install.assert_not_called()
    rmtree.assert_not_called()
    _assert_victim_intact(victim)
    # No lock file / directory leaked either.
    assert sorted(p.name for p in (tmp_path / "versions").iterdir()) == []


@pytest.mark.parametrize("bad", ["../config", "..", "../../config", "/etc", "x/../../config"])
def test_install_rejects_traversal_and_does_not_rmtree(tmp_path, bad):
    """``_install`` is the rmtree site the advisory describes; call it
    directly so the manager is safe even if a caller skips ``ensure_version``."""
    victim = _victim(tmp_path)
    vm = _vm(tmp_path)
    with pytest.raises(ValueError):
        vm._install(bad)
    _assert_victim_intact(victim)


@pytest.mark.parametrize("bad", ["../config", "..", "/etc", "2026.3.1/../../config"])
def test_venv_path_and_derived_paths_reject(tmp_path, bad):
    vm = _vm(tmp_path)
    for fn in (vm._venv_path, vm._esphome_bin, vm.get_esphome_path):
        with pytest.raises(ValueError):
            fn(bad)
    with pytest.raises(ValueError):
        with vm._install_file_lock(bad):
            pass
    assert not (tmp_path / ".install-..lock").exists()


def test_symlinked_version_dir_pointing_outside_is_refused(tmp_path):
    """A version-shaped name that is a symlink to elsewhere resolves outside
    the base: refuse rather than follow it into an rmtree."""
    victim = _victim(tmp_path)
    vm = _vm(tmp_path)
    os.symlink(victim, vm._base / "2026.3.1")
    with pytest.raises(ValueError):
        vm._venv_path("2026.3.1")
    with pytest.raises(ValueError):
        vm.ensure_version("2026.3.1")
    _assert_victim_intact(victim)


def test_rmtree_guard_refuses_paths_not_directly_in_base(tmp_path):
    victim = _victim(tmp_path)
    vm = _vm(tmp_path)
    nested = vm._base / "2026.3.1" / "lib"
    nested.mkdir(parents=True)
    for target in (victim, vm._base, nested, vm._base / ".." / "config", tmp_path):
        with pytest.raises(ValueError):
            vm._rmtree_venv(target)
    _assert_victim_intact(victim)
    assert nested.is_dir()


def test_evict_lru_never_deletes_a_tampered_entry_outside_base(tmp_path):
    victim = _victim(tmp_path)
    vm = _vm(tmp_path)
    vm._lru["2026.3.1"] = victim  # as if something corrupted the LRU map
    with vm._lock:
        vm._evict_lru()
    _assert_victim_intact(victim)


def test_non_version_dirs_in_base_are_not_loaded_or_evictable(tmp_path):
    base = tmp_path / "versions"
    for name in ("cache", "slots", "weird name", "2026.3.1"):
        d = base / name / "bin"
        d.mkdir(parents=True)
        (d / "esphome").write_text("#!/bin/sh\n")
    vm = VersionManager(versions_base=base, max_versions=3)
    assert vm.installed_versions() == ["2026.3.1"]


def test_write_server_active_version_ignores_invalid(tmp_path):
    version_manager.write_server_active_version(tmp_path, "../evil")
    assert not (tmp_path / version_manager.SERVER_ACTIVE_VERSION_FILE).exists()
    version_manager.write_server_active_version(tmp_path, "2026.3.1")
    assert version_manager.read_server_active_versions(tmp_path) == {"2026.3.1"}


@pytest.mark.parametrize("good", ["2026.3.1", "2026.4.0b2", "2026.5.0dev1", "1.20.0"])
def test_legit_versions_still_install_and_reinstall(tmp_path, good):
    """Happy path: a valid version resolves inside the base, installs via the
    (stubbed) pip step, and a stale partial venv is wiped and rebuilt."""
    vm = _vm(tmp_path)
    venv = vm._base / good
    assert vm._venv_path(good) == venv

    def fake_pip_install(self, version):  # replaces the heavy subprocess part only
        d = self._venv_path(version)
        if d.exists():
            self._rmtree_venv(d)
        (d / "bin").mkdir(parents=True)
        (d / "bin" / "esphome").write_text("#!/bin/sh\n")

    with patch.object(VersionManager, "_install", fake_pip_install):
        with patch.object(VersionManager, "_is_installed", lambda self, v: False):
            path = vm.ensure_version(good)
    assert path == str(venv / "bin" / "esphome")
    assert good in vm.installed_versions()

    # _rmtree_venv really removes a legit venv dir.
    vm._rmtree_venv(venv)
    assert not venv.exists()
