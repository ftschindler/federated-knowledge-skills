"""The evidence guard, against crafted trees and against this repository.

A guard exercised only against a conformant repository passes just as happily
once it has stopped checking anything, so most of these assert that a stale or
missing recording is *caught*.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from evidence_check import REPO_ROOT, SCENARIOS, SCHEMA_VERSION, check_all, kit_files, sha256_of

pytestmark = pytest.mark.python_scripts

CHECK_EVIDENCE = REPO_ROOT / ".scripts" / "check_evidence.py"


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def recorded_kit(root: Path, name: str = "fkb", *, outcome: str = "pass") -> dict[str, Path]:
    """A skill, its rule and the scenarios, with evidence covering all of them."""
    files = {
        "skill": write(root / "skills" / name / "SKILL.md", f"---\nname: {name}\ndescription: A skill.\n---\n"),
        "rule": write(root / "rules" / f"{name}.md", "# Rule\n"),
        **{scenario: write(root / scenario, "# scenario\n") for scenario in SCENARIOS},
    }
    document = {
        "schema_version": SCHEMA_VERSION,
        "kit": name,
        "files": [
            {"path": path.relative_to(root).as_posix(), "sha256": sha256_of(path)} for path in sorted(files.values())
        ],
        "recorded": {"at": "2026-01-01T00:00:00Z", "by": "A Contributor <a@example.com>"},
        "runs": [{"test": "tests.test_fkb_skill::test_something", "outcome": outcome}],
        "outcome": outcome,
    }
    write(root / "tests" / "evidence" / f"{name}.json", json.dumps(document, indent=2) + "\n")
    return files


def test_a_kit_with_matching_evidence_passes(tmp_path: Path) -> None:
    recorded_kit(tmp_path)
    assert check_all(tmp_path) == []


def test_a_kit_with_no_evidence_at_all_is_caught(tmp_path: Path) -> None:
    write(tmp_path / "skills" / "fkb" / "SKILL.md", "---\nname: fkb\n---\n")
    assert any("no evidence" in problem for problem in check_all(tmp_path))


def test_a_skill_edited_after_recording_is_caught(tmp_path: Path) -> None:
    files = recorded_kit(tmp_path)
    files["skill"].write_text("---\nname: fkb\ndescription: Changed.\n---\n", encoding="utf-8")
    assert any("has changed since the evidence was recorded" in problem for problem in check_all(tmp_path))


def test_a_scenario_edited_after_recording_is_caught(tmp_path: Path) -> None:
    """A recording describes what was asked as much as the skill that answered."""
    files = recorded_kit(tmp_path)
    files["tests/test_fkb_skill.py"].write_text("# a different scenario\n", encoding="utf-8")
    assert any("test_fkb_skill.py has changed" in problem for problem in check_all(tmp_path))


def test_a_reference_added_after_recording_is_caught(tmp_path: Path) -> None:
    """The failure a hash-only check misses: new bytes nobody has tried."""
    recorded_kit(tmp_path)
    write(tmp_path / "skills" / "fkb" / "references" / "new.md", "# New\n")
    assert any("not covered by the evidence" in problem for problem in check_all(tmp_path))


def test_evidence_covering_a_file_that_is_gone_is_caught(tmp_path: Path) -> None:
    files = recorded_kit(tmp_path)
    files["rule"].unlink()
    assert any("no longer part of the kit" in problem for problem in check_all(tmp_path))


def test_a_recorded_failure_is_committable_and_still_fails_the_check(tmp_path: Path) -> None:
    recorded_kit(tmp_path, outcome="fail")
    assert any("recorded outcome is 'fail'" in problem for problem in check_all(tmp_path))


def test_a_skill_and_a_rule_of_the_same_name_are_one_kit(tmp_path: Path) -> None:
    files = recorded_kit(tmp_path)
    assert kit_files(tmp_path) == {"fkb": sorted(path.relative_to(tmp_path).as_posix() for path in files.values())}


def test_unreadable_evidence_is_reported_rather_than_raised(tmp_path: Path) -> None:
    recorded_kit(tmp_path)
    (tmp_path / "tests" / "evidence" / "fkb.json").write_text("{not json", encoding="utf-8")
    assert any("not valid JSON" in problem for problem in check_all(tmp_path))


def test_the_committed_evidence_describes_what_is_committed() -> None:
    """The check CI runs instead of an agent: this repository's own recording is current."""
    result = subprocess.run(
        [sys.executable, str(CHECK_EVIDENCE)], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
