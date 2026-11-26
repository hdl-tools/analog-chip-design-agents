"""memory_root.py: prefixed domain dirs, installed-copy resolution, no workspace fallback."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
RESOLVER = REPO / "plugins" / "infrastructure" / "skills" / "analog-memory-keeper" / "memory_root.py"


def _resolve(script: Path, tmp: Path, *args, **env):
    e = {k: v for k, v in os.environ.items() if not k.startswith("CHIP_DESIGN_MEMORY")}
    e.update(XDG_DATA_HOME=str(tmp / "xdg"), **env)
    return subprocess.run([sys.executable, str(script), *args], cwd=tmp,
                          capture_output=True, text=True, timeout=60, env=e)


def test_repo_seed_lands_under_prefixed_names(tmp_path):
    res = _resolve(RESOLVER, tmp_path, "--init")
    assert res.returncode == 0, res.stderr
    root = tmp_path / "xdg" / "chip-design-agents" / "analog" / "memory"
    assert (root / "analog-architecture" / "knowledge.md").is_file()
    assert (root / "analog-infrastructure" / "knowledge.md").is_file()
    assert not (root / "architecture").exists() and not (root / "infrastructure").exists()


def test_legacy_dirs_renamed_in_central_root_only(tmp_path):
    root = tmp_path / "xdg" / "chip-design-agents" / "analog" / "memory"
    (root / "architecture").mkdir(parents=True)
    (root / "architecture" / "experiences.jsonl").write_text("{}\n")
    assert _resolve(RESOLVER, tmp_path).returncode == 0
    assert (root / "analog-architecture" / "experiences.jsonl").is_file()
    shared = tmp_path / "shared"
    (shared / "architecture").mkdir(parents=True)
    assert _resolve(RESOLVER, tmp_path, CHIP_DESIGN_MEMORY_ROOT=str(shared)).returncode == 0
    assert (shared / "architecture").is_dir()  # may be another suite's: untouched


def test_installed_copy_resolves_central_and_ignores_workspace_memory(tmp_path):
    inst = tmp_path / "store" / "analog-design-infrastructure" / "skills" / "analog-memory-keeper"
    inst.mkdir(parents=True)
    shutil.copy(RESOLVER, inst / "memory_root.py")
    (tmp_path / "memory" / "architecture").mkdir(parents=True)  # e.g. another suite's seed
    res = _resolve(inst / "memory_root.py", tmp_path)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == str(tmp_path / "xdg" / "chip-design-agents" / "analog" / "memory")


def test_unwritable_root_fails_instead_of_falling_back(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        if os.access(ro, os.W_OK):  # running as root
            return
        res = _resolve(RESOLVER, tmp_path, CHIP_DESIGN_MEMORY_ROOT=str(ro / "mem"))
        assert res.returncode != 0 and "not writable" in res.stderr
    finally:
        ro.chmod(0o700)
