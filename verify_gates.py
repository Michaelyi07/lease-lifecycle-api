# -*- coding: utf-8 -*-
"""verify_gates.py — per-AC verification gates (pytest-subset mode).

每条 AC 跑一个聚焦 pytest 子集，报告真实 pytest summary 行；exit 0 仅当全过。
GATES 表按本单验收标准填（AC 描述 -> 测试节点名列表）。
"""
from __future__ import annotations

import subprocess
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

PY = sys.executable
GATES = [
    ("AC1 续约后新租约起租日等于原到期日次日",
     ["tests/test_acceptance.py::test_c1_renewal_start_equals_day_after_expiry"]),
    ("AC2 提前终止后对应工位在终止日次日变为空置",
     ["tests/test_acceptance.py::test_c2_workstation_vacant_day_after_termination"]),
    ("AC3 任一步骤失败时整体回滚",
     ["tests/test_acceptance.py::test_c3_rollback_on_rule_failure",
      "tests/test_acceptance.py::test_rollback_on_mid_operation_exception_change"]),
    ("Edge cases (chain integrity / conflict list / future termination / "
     "constraint)",
     ["tests/test_edges.py::test_renewing_an_already_renewed_lease_is_rejected",
      "tests/test_edges.py::test_renewing_a_terminated_lease_is_rejected",
      "tests/test_edges.py::test_terminating_a_lease_whose_term_already_ended_is_rejected",
      "tests/test_edges.py::test_future_termination_date_gets_expiring_status",
      "tests/test_edges.py::test_reduction_targeting_occupied_seats_rejected_with_conflict_list",
      "tests/test_edges.py::test_exclusion_constraint_blocks_overlapping_workstation_lease"]),
]


def main() -> None:
    ok_all = True
    for name, nodeids in GATES:
        r = subprocess.run([PY, "-m", "pytest", "-q", "--tb=short", *nodeids],
                           capture_output=True, text=True)
        lines = (r.stdout or "").strip().splitlines()
        summary = lines[-1] if lines else "(no output)"
        ok = r.returncode == 0
        ok_all = ok_all and ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name}\n       {summary}")
    print("=" * 60)
    print("ALL GATES:", "PASS" if ok_all else "FAIL")
    sys.exit(0 if ok_all else 1)


if __name__ == "__main__":
    main()
