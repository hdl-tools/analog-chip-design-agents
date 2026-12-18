"""Each orchestrator's `## Stage Sequence` names exactly the `## Stage:` sections of its skill(s),
so a stage added to one (e.g. ams-integration's chip_drc_erc) cannot be missing from the other."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
AGENTS = sorted(REPO.glob("plugins/*/agents/*.md"))


def _skill_stages(agent_text: str) -> set[str]:
    stages: set[str] = set()
    for name in re.findall(r"analog-chip-design-agents:([\w-]+)", agent_text):
        for skill in REPO.glob(f"plugins/*/skills/{name}/SKILL.md"):
            stages |= set(re.findall(r"^## Stage: (\w+)", skill.read_text(encoding="utf-8"), re.M))
    return stages


@pytest.mark.parametrize("agent", AGENTS, ids=[a.stem for a in AGENTS])
def test_stage_sequence_matches_skill(agent):
    text = agent.read_text(encoding="utf-8")
    stages = _skill_stages(text)
    if not stages:
        pytest.skip("skill defines no per-stage sections (pipeline control flow)")
    m = re.search(r"^## Stage Sequence\n(.+)$", text, re.M)
    assert m, f"{agent.name}: no ## Stage Sequence line"
    seq = [s.strip() for s in m.group(1).split("→")]
    assert len(seq) == len(set(seq)), seq
    assert set(seq) == stages, {"only_in_agent": sorted(set(seq) - stages),
                                "only_in_skill": sorted(stages - set(seq))}
