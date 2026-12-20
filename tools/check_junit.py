"""Require evidence of executed tests. Keep the reason for every named skip in the CI summary."""

from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path


def check(report: Path, *, qualification: bool = False) -> str:
    cases = list(ET.parse(report).iter("testcase"))
    skipped = Counter(s.get("message", "unspecified") for case in cases for s in case.findall("skipped"))
    failed = sum(case.find("failure") is not None or case.find("error") is not None for case in cases)
    run = len(cases) - sum(skipped.values())
    if not run or failed or (qualification and skipped):
        raise ValueError(f"executed={run} failed={failed} skipped={sum(skipped.values())}. Qualification requires all cases.")
    lines = [f"Executed {run} tests. Skipped {sum(skipped.values())}."]
    lines.extend(f"- {count} × {reason}" for reason, count in sorted(skipped.items()))
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    summary = check(Path(sys.argv[1]), qualification="--qualification" in sys.argv[2:])
    print(summary)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(path).open("a", encoding="utf-8") as out:
            out.write(summary)
