#!/usr/bin/env python3
"""Run every test here: the menu's, the template's, and each program's.

    python3 tests/run_all.py
"""

import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
suites = [ROOT / "tests/run_tests.py", ROOT / "template/tests/run_tests.py"]
suites += sorted(ROOT.glob("programs/*/tests/run_tests.py"))

failed = []
for suite in suites:
    name = suite.parent.parent.name if suite.parent.parent != ROOT else "the menu"
    done = subprocess.run([sys.executable, str(suite)], capture_output=True, text=True)
    last = (done.stdout.strip().splitlines() or ["no output"])[-1]
    print(f"{'ok    ' if done.returncode == 0 else 'FAILED'} {name:<12} {last}")
    if done.returncode:
        failed.append(name)
        print("\n".join(line for line in done.stdout.splitlines() if not line.startswith("ok ")))
        print(done.stderr)
print("All passed." if not failed else f"Failed: {', '.join(failed)}")
sys.exit(1 if failed else 0)
