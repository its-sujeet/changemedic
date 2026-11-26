#!/usr/bin/env python3
"""Author, validate and test an AI patch proposal — entirely offline.

    .venv/bin/python scripts/ai-patch.py inc-... \
        --source services/demo-payments-api --buggy \
        --author fixture --diff deploy/ai/fixture-fee.diff \
        --out /tmp/ai-patch.json

With --author http it calls CM_AI_URL using the same OpenAI-compatible endpoint
as the advisory reviewer. No kubeconfig, cloud credentials or network egress are
given to the sandbox; a proposal that fails tests is recorded as `rejected`,
never as `ready`. Nothing here applies the patch to a running workload.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services" / "changemedic-api"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("incident")
    parser.add_argument("--source", default="services/demo-payments-api")
    parser.add_argument("--author", choices=("fixture", "http"), default="fixture")
    parser.add_argument("--diff", help="unified diff for --author fixture")
    parser.add_argument("--out", default="")
    parser.add_argument("--buggy", action="store_true", help="overlay the v1.1.0 regression snapshot")
    args = parser.parse_args()

    from changemedic.config import Settings, get_settings
    from changemedic.db import init_db
    from changemedic.patch import FixtureAuthor, HTTPAuthor, propose

    settings: Settings = get_settings()
    init_db()

    if args.author == "fixture":
        if not args.diff:
            parser.error("--author fixture needs --diff")
        author = FixtureAuthor(Path(args.diff).read_text())
    else:
        if not settings.ai_url:
            parser.error("--author http needs CM_AI_URL")
        author = HTTPAuthor(settings)

    proposal = propose(args.incident, author=author, settings=settings)
    sandbox = Path(tempfile.mkdtemp(prefix="cm-ai-patch-"))
    try:
        source = Path(args.source)
        if not source.is_absolute():
            source = ROOT / source
        work = sandbox / "src"
        shutil.copytree(source, work)
        if args.buggy:
            bug = work / "variants" / "v1.1.0" / "fee.py"
            if bug.exists():
                shutil.copy(bug, work / "payments_api" / "fee.py")

        (work / "proposal.diff").write_text(proposal["diff"])
        check = subprocess.run(
            ["git", "apply", "--check", "proposal.diff"],
            cwd=work, capture_output=True, text=True,
        )
        if check.returncode:
            proposal.update(status="rejected", stage="git-apply", test_output=check.stderr[-4000:])
        else:
            subprocess.run(["git", "apply", "proposal.diff"], cwd=work, check=True)
            tests = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "tests"],
                cwd=work, capture_output=True, text=True,
            )
            proposal.update(
                status="ready" if tests.returncode == 0 else "rejected",
                stage="tests",
                test_output=(tests.stdout + tests.stderr)[-4000:],
            )
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)

    text = json.dumps(proposal, indent=2)
    if args.out:
        Path(args.out).write_text(text)
    print(text)
    return 0 if proposal["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
