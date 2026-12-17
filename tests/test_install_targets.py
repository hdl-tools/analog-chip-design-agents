"""Regression tests for ides/install_targets.py, the generators shared by
install.sh and install.ps1."""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "ides" / "install_targets.py"
SKILLS = sorted(REPO.glob("plugins/*/skills/*/SKILL.md"))


def run(*args, ok=True):
    p = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                       capture_output=True, text=True)
    if ok:
        assert p.returncode == 0, p.stdout + p.stderr
    return p


def backups(path):
    return sorted(path.parent.glob(path.name + ".bak*"))


def test_copilot_writes_one_file_per_skill(tmp_path):
    # infrastructure has two skills: a per-domain filename would overwrite one.
    run("copilot", REPO, tmp_path)
    out = sorted((tmp_path / ".github" / "instructions").glob("*.instructions.md"))
    assert len(out) == len(SKILLS)
    assert {p.name for p in out} >= {"analog-infrastructure.instructions.md",
                                     "analog-memory-keeper.instructions.md"}
    assert (tmp_path / ".github" / "copilot-instructions.md").is_file()


def test_foreign_file_is_backed_up_and_own_file_is_not(tmp_path):
    target = tmp_path / "AGENTS.md"
    target.write_text("# my own agent notes\n")
    run("codex", REPO, target)
    (bak,) = backups(target)
    assert bak.read_text() == "# my own agent notes\n"
    assert "analog-chip-design-agents" in target.read_text()
    run("codex", REPO, target)  # re-install over our own output: no new backup
    assert len(backups(target)) == 1


def test_written_files_are_not_private(tmp_path):
    target = tmp_path / "GEMINI.md"
    run("gemini", REPO, target)
    assert stat.S_IMODE(os.stat(target).st_mode) & 0o044, "mkstemp's 0600 leaked through"


def test_gemini_imports_are_relative_and_resolve(tmp_path):
    if " " in str(REPO):
        pytest.skip("checkout path has whitespace; imports are inlined instead")
    proj = tmp_path / "proj"
    target = proj / "GEMINI.md"
    run("gemini", REPO, target)
    imports = [ln[1:].strip() for ln in target.read_text().splitlines() if ln.startswith("@")]
    assert imports, "expected @-imports"
    for imp in imports:
        assert not os.path.isabs(imp) and "\\" not in imp
        assert (proj / imp).resolve().is_file(), imp


def test_opencode_merges_without_clobbering_user_settings(tmp_path):
    target = tmp_path / "opencode.json"
    target.write_text(json.dumps({"model": "my/model", "provider": {"x": {"a": 1}},
                                  "mode": {"mine": {"prompt": "keep"}}}))
    run("opencode", REPO, target)
    d = json.loads(target.read_text())
    assert d["model"] == "my/model"
    assert d["provider"] == {"x": {"a": 1}}
    assert d["mode"]["mine"] == {"prompt": "keep"}
    assert sum(k.startswith("analog-") for k in d["mode"]) == 16
    assert backups(target), "previous config should be backed up"


def test_opencode_never_sets_top_level_model(tmp_path):
    target = tmp_path / "opencode.json"
    run("opencode", REPO, target)
    assert "model" not in json.loads(target.read_text())


@pytest.mark.parametrize("cmd,name", [("opencode", "opencode.json"),
                                      ("claude-settings", "settings.json")])
def test_unparsable_json_is_left_untouched(tmp_path, cmd, name):
    target = tmp_path / name
    target.write_text("{ not json")
    if cmd == "claude-settings":
        p = run(cmd, target, "analog-chip-design-agents", REPO, ok=False)
    else:
        p = run(cmd, REPO, target, ok=False)
    assert p.returncode != 0
    assert target.read_text() == "{ not json"


def test_claude_settings_preserves_existing_keys(tmp_path):
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"theme": "dark", "enabledPlugins": {"other@x": True}}))
    run("claude-settings", target, "analog-chip-design-agents", REPO)
    d = json.loads(target.read_text())
    assert d["theme"] == "dark"
    assert d["enabledPlugins"]["other@x"] is True
    assert sum(k.endswith("@analog-chip-design-agents") for k in d["enabledPlugins"]) == 16
    assert "analog-chip-design-agents" in d["extraKnownMarketplaces"]


def test_crlf_frontmatter_is_stripped(tmp_path):
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        import install_targets as it
    finally:
        sys.path.pop(0)
    f = tmp_path / "SKILL.md"
    f.write_bytes(b"---\r\nname: x\r\ndescription: y\r\n---\r\n\r\n# Body\r\n")
    assert it.body(str(f)).startswith("# Body")


@pytest.mark.skipif(not __import__("shutil").which("node"), reason="node not installed")
def test_npm_installer_matches_shared_generators(tmp_path):
    """bin/install.mjs is the Python-free path: same Copilot file set, same backup rule."""
    home, proj = tmp_path / "home", tmp_path / "proj dir"
    home.mkdir()
    proj.mkdir()
    (proj / "AGENTS.md").write_text("# mine\n")
    env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home),
           "XDG_DATA_HOME": str(home / ".local" / "share"),
           "CODEX_HOME": str(home / ".codex"), "ANALOG_AGENTS_BIN": str(home / "bin")}
    for ide in ("copilot", "codex"):
        p = subprocess.run(["node", str(REPO / "bin" / "install.mjs"), "--ide", ide, "--yes"],
                           cwd=proj, env=env, capture_output=True, text=True)
        assert p.returncode == 0, p.stdout + p.stderr
    out = list((proj / ".github" / "instructions").glob("*.instructions.md"))
    assert len(out) == len(SKILLS)
    assert backups(proj / "AGENTS.md")
