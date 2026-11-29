"""Reverse control: prove the acceptance tests are not vacuous.

Each case copies the source tree into a temporary directory, applies one
deliberate defect (the kind a careless implementation would ship), runs the test
suite, and records whether the suite turned red. A green suite under a mutation
would mean the corresponding requirement is not actually pinned down.

Usage:  python scripts/reverse_control.py
Writes: logs/reverse-control.txt
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = Path("app/services/cancellation.py")
ROUTES = Path("app/api/mini_academy.py")

MUTATIONS = [
    {
        "name": "idempotency_guard_removed",
        "file": SERVICE,
        "find": "    if enrollment.status == STATUS_CANCELLED:\n        return CancelOutcome(",
        "repl": "    if False:\n        return CancelOutcome(",
        "expect_red": "test_cancel_twice_is_idempotent_and_writes_only_one_refund_row",
    },
    {
        "name": "late_window_also_refunds",
        "file": SERVICE,
        "find": "        refunded = False\n        amount = 0\n        message = LATE_CANCEL_MESSAGE",
        "repl": "        refunded = True\n        amount = int(enrollment.entitlement_amount_cents or 0)\n        message = LATE_CANCEL_MESSAGE",
        "expect_red": "test_cancel_after_deadline_keeps_entitlement_and_writes_no_ledger_row",
    },
    {
        "name": "foreign_id_reported_as_403",
        "file": ROUTES,
        "find": "status_code=status.HTTP_404_NOT_FOUND,\n            detail={\"code\": \"enrollment_not_found\"",
        "repl": "status_code=403,\n            detail={\"code\": \"enrollment_not_found\"",
        "expect_red": "test_cancel_with_another_members_enrollment_returns_404",
    },
    {
        "name": "started_session_guard_removed",
        "file": SERVICE,
        "find": "    if now >= start_at:",
        "repl": "    if False:",
        "expect_red": "test_cancel_after_session_started_returns_409",
    },
    {
        "name": "deadline_boundary_inclusive",
        "file": SERVICE,
        "find": "    elif now < deadline:",
        "repl": "    elif now <= deadline:",
        "expect_red": "test_deadline_boundary_is_exclusive_on_the_early_side",
    },
]


def run_suite(workdir: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-o", "addopts=", "-q", "--no-header", "-p", "no:cacheprovider"],
        cwd=workdir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main() -> int:
    lines = ["reverse control - each mutation must turn the suite red", ""]
    failures = 0
    for case in MUTATIONS:
        with tempfile.TemporaryDirectory(prefix="academy-mut-") as tmp:
            work = Path(tmp) / "proj"
            shutil.copytree(
                ROOT,
                work,
                ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.sqlite3", ".git", "logs", "docs"),
            )
            target = work / case["file"]
            source = target.read_text(encoding="utf-8")
            if case["find"] not in source:
                lines.append(case["name"] + "|SETUP_FAIL|pattern not found|FAIL")
                failures += 1
                continue
            target.write_text(source.replace(case["find"], case["repl"], 1), encoding="utf-8")
            code, output = run_suite(work)
            red = code != 0
            named_test_red = "FAILED" in output and case["expect_red"] in output
            verdict = "PASS" if (red and named_test_red) else "FAIL"
            if verdict == "FAIL":
                failures += 1
            failed_names = sorted(
                {
                    token.split("::")[-1].split(" ")[0]
                    for token in output.split()
                    if token.startswith("tests/") and "FAILED" in output
                }
            )
            tail = [ln for ln in output.splitlines() if ln.startswith("FAILED") or "passed" in ln or "failed" in ln]
            lines.append(
                "|".join(
                    [
                        case["name"],
                        "exit=" + str(code),
                        "expected_red_test=" + case["expect_red"],
                        "red=" + str(red),
                        "named=" + str(named_test_red),
                        verdict,
                    ]
                )
            )
            for entry in tail[:4]:
                lines.append("  " + entry.strip())
    lines.append("")
    lines.append("summary=cases:" + str(len(MUTATIONS)) + ",red_as_expected:" + str(len(MUTATIONS) - failures) + ",unexpected:" + str(failures))
    text = "\n".join(lines) + "\n"
    out = ROOT / "logs" / "reverse-control.txt"
    out.write_text(text, encoding="utf-8")
    print(text)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
