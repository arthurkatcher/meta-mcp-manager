#!/usr/bin/env python3
"""Run scenario evals and write JSON report."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    report = ROOT / "eval-report.json"
    cmd = [
        sys.executable,
        "-m",
        "pytest",
        "tests/eval",
        "tests/integration",
        "tests/unit",
        "-q",
        "--tb=line",
    ]
    proc = subprocess.run(cmd, cwd=ROOT)
    data = {
        "exit_code": proc.returncode,
        "command": cmd,
        "ok": proc.returncode == 0,
    }
    report.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(json.dumps(data, indent=2))
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
