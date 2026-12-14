#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""Run the agent layer against your own assistant, and record what it did.

This is the layer the others cannot reach. They run code; none of them can tell
you that a model, handed this skill, actually follows it. Only asking one can.

The scenarios are the `agent`-marked tests: each builds a disposable agent - a
temp HOME holding only the skill and a seeded world - asks it to do something,
and asserts on what it leaves on disk. They run here rather than in CI because a
CI runner has no credentials, and opencode's free models are out of quota there.
Your opencode credentials are the one thing copied into each agent, and they are
never written to the recording.

What CI sees is `tests/evidence/<kit>.json`: the outcome of every scenario, and
the hash of every file the recording describes. `.scripts/check_evidence.py` is
the offline half, and fails the build when any of those files changed since.

Usage:
  record_evidence.py <kit> [--model PROVIDER/MODEL] [pytest args...]

  <kit>      a directory under skills/ or a file stem under rules/
  --model    passed to every `opencode run --model`; defaults to opencode's own
"""

from __future__ import annotations

import argparse
import getpass
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parent.parent
EVIDENCE_DIR = REPO_ROOT / "tests" / "evidence"
RUN_TESTS = REPO_ROOT / ".scripts" / "run-tests.py"


def load(name: str, path: Path) -> ModuleType:
    """Load a sibling by path: `.scripts` and `tests` are not importable packages."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:  # pragma: no cover - a broken checkout
        sys.exit(f"record_evidence: cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check_evidence = load("check_evidence", REPO_ROOT / ".scripts" / "check_evidence.py")
sys.path.insert(0, str(REPO_ROOT / "tests"))
disposable_agent = load("disposable_agent", REPO_ROOT / "tests" / "disposable_agent.py")


def fail(message: str) -> None:
    sys.exit(f"record_evidence: {message}")


def scrub(text: str) -> str:
    """Remove this machine from the recording.

    A failure message carries the sandbox path, which carries the username, and
    a recording committed to a shared repository has no business naming either.
    """
    text = text.replace(tempfile.gettempdir(), "<tmp>").replace(str(REPO_ROOT), "<repo>")
    text = text.replace(str(Path.home()), "<home>")
    try:
        user = getpass.getuser()
    except (KeyError, OSError):  # pragma: no cover - a machine with no login name
        user = ""
    if user:
        text = re.sub(rf"\b{re.escape(user)}\b", "<user>", text)
    return text


def scenarios_from(junit: Path) -> list[dict]:
    """One entry per scenario pytest ran, with its outcome and, if it failed, why."""
    runs = []
    for case in ET.parse(junit).getroot().iter("testcase"):
        outcome = "pass"
        reason = ""
        for tag, verdict in (("failure", "fail"), ("error", "fail"), ("skipped", "skip")):
            element = case.find(tag)
            if element is not None:
                outcome = verdict
                reason = (element.get("message") or "").strip().splitlines()[0:1]
                reason = scrub(reason[0]) if reason else ""
                break
        entry = {"test": f"{case.get('classname')}::{case.get('name')}", "outcome": outcome}
        if reason:
            entry["reason"] = reason
        runs.append(entry)
    return runs


def git_identity() -> str:
    def config(key: str) -> str:
        return subprocess.run(
            ["git", "config", key], cwd=REPO_ROOT, capture_output=True, text=True, check=False
        ).stdout.strip()

    return f"{config('user.name')} <{config('user.email')}>".strip()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("kit", help="a directory under skills/ or a file stem under rules/")
    parser.add_argument("--model", help="passed to every `opencode run --model`")
    args, pytest_args = parser.parse_known_args()

    kits = check_evidence.kit_files(REPO_ROOT)
    if args.kit not in kits:
        fail(f"no kit called {args.kit!r}; there is {', '.join(sorted(kits)) or 'none'}")

    real_data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    if not (real_data / "opencode" / "auth.json").is_file():
        fail(
            "no opencode credentials found. Log in with `opencode auth login` first: "
            "this layer runs against the assistant you have already authenticated."
        )

    env = dict(os.environ)
    if args.model:
        env[disposable_agent.MODEL_VARIABLE] = args.model

    with tempfile.TemporaryDirectory(prefix=f"evidence-{args.kit}-") as scratch:
        junit = Path(scratch) / "junit.xml"
        command = [sys.executable, str(RUN_TESTS), "agent", f"--junitxml={junit}", *(pytest_args or ["-v"])]
        subprocess.run(command, cwd=REPO_ROOT, env=env, check=False)
        if not junit.is_file():
            fail("pytest wrote no report, so there is nothing to record")
        runs = scenarios_from(junit)

    if not runs:
        fail("no scenario ran, so there is nothing to record")
    outcome = "pass" if all(run["outcome"] == "pass" for run in runs) else "fail"

    evidence = {
        "schema_version": check_evidence.SCHEMA_VERSION,
        "kit": args.kit,
        "files": [{"path": path, "sha256": check_evidence.sha256_of(REPO_ROOT / path)} for path in kits[args.kit]],
        "recorded": {
            "at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "by": git_identity(),
            "opencode_version": disposable_agent.OPENCODE_VERSION,
            "model": args.model or "opencode default",
            "platform": sys.platform,
        },
        "runs": runs,
        "outcome": outcome,
    }

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    destination = EVIDENCE_DIR / f"{args.kit}.json"
    # Canonical JSON: sorted keys, two-space indent, LF, trailing newline, so no
    # formatting hook edits a recording after it was recorded.
    destination.write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {destination.relative_to(REPO_ROOT).as_posix()}: {outcome}", file=sys.stderr)
    return 0 if outcome == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
