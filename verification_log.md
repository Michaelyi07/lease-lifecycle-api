# Verification Log — Lease Renewal, Change and Termination API

All commands below were actually executed on 2026-12-05 and the output is
recorded as run. The only edits to the raw captures are placeholder
substitutions for local filesystem paths (e.g. `<repo-root>`,
`<venv>/python.exe`) so no machine-specific paths are published; no test
result lines were altered. Raw captures are kept in `evidence/`.

## Environment

| Item | Value |
|---|---|
| OS | Windows (win32), bash shell |
| Python | 3.13.14 (venv, isolated) |
| PostgreSQL | 16.9 (`postgres (PostgreSQL) 16.9` from `postgres --version`) at 127.0.0.1:5433, user postgres, local EDB binaries |
| fastapi | 0.165.1 |
| SQLAlchemy | 2.0.59 |
| alembic | 1.20.1 |
| psycopg | 3.3.9 |
| pytest | 9.2.0 (anyio 4.16.0) |
| httpx | 0.29.0 |

The schema is created by `alembic upgrade head` against a real PostgreSQL 16
database (never create_all). Tests and the demo run against PostgreSQL 16.9.

## 1. Full test suite

```
$ export DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5433/lease_lifecycle_test
$ python -m pytest -v
============================= test session starts =============================
platform win32 -- Python 3.13.14, pytest-9.2.0, pluggy-1.7.0 -- D:\tmp\delivery-venvs\3228\Scripts\python.exe
cachedir: .pytest_cache
rootdir: ...
configfile: pytest.ini
testpaths: tests
plugins: anyio-4.16.0
collecting ... collected 16 items

tests/test_acceptance.py::test_c1_renewal_start_equals_day_after_expiry PASSED [  6%]
tests/test_acceptance.py::test_renewal_amounts_come_exclusively_from_rule_function PASSED [ 12%]
tests/test_acceptance.py::test_c2_workstation_vacant_day_after_termination PASSED [ 18%]
tests/test_acceptance.py::test_c3_rollback_on_rule_failure PASSED        [ 25%]
tests/test_acceptance.py::test_rollback_on_mid_operation_exception_change PASSED [ 31%]
tests/test_edges.py::test_renewing_an_already_renewed_lease_is_rejected PASSED [ 37%]
tests/test_edges.py::test_renewing_a_terminated_lease_is_rejected PASSED [ 43%]
tests/test_edges.py::test_renewal_with_override_copies_terms_only_when_absent PASSED [ 50%]
tests/test_edges.py::test_terminating_a_lease_whose_term_already_ended_is_rejected PASSED [ 56%]
tests/test_edges.py::test_future_termination_date_gets_expiring_status PASSED [ 62%]
tests/test_edges.py::test_reduction_targeting_occupied_seats_rejected_with_conflict_list PASSED [ 68%]
tests/test_edges.py::test_reduction_of_vacant_seat_allowed_and_recorded PASSED [ 75%]
tests/test_edges.py::test_expansion_adds_workstation_status_history_and_change_record PASSED [ 81%]
tests/test_edges.py::test_outbox_event_published_per_operation PASSED    [ 87%]
tests/test_edges.py::test_exclusion_constraint_blocks_overlapping_workstation_lease PASSED [ 93%]
tests/test_edges.py::test_unknown_lease_returns_404 PASSED               [ 88%]
tests/test_edges.py::test_termination_date_before_lease_start_rejected PASSED [ 94%]
tests/test_edges.py::test_workstation_really_leasable_from_day_after_termination PASSED [100%]

======================= 18 passed, 2 warnings in 16.75s =======================
```

Full raw output: `evidence/pytest_v_full.txt`.

## 2. Per-AC gates

```
$ python verify_gates.py
[PASS] AC1 续约后新租约起租日等于原到期日次日
       1 passed, 2 warnings in 3.60s
[PASS] AC2 提前终止后对应工位在终止日次日变为空置
       1 passed, 2 warnings in 2.78s
[PASS] AC3 任一步骤失败时整体回滚
       2 passed, 2 warnings in 3.86s
[PASS] Edge cases (chain integrity / conflict list / future termination / constraint)
       6 passed, 2 warnings in 6.53s
============================================================
ALL GATES: PASS
```

Raw output: `evidence/verify_gates_output.txt`.

## 3. Scripted demo (renewal → expansion → termination → injected failure)

```
$ export DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5433/lease_lifecycle_test
$ python scripts/demo.py
INFO  [alembic.runtime.migration] Running upgrade  -> 0001_lease_lifecycle, lease lifecycle tables (S2-SPACE-007)
DATABASE_URL host/port: 127.0.0.1:5433/lease_lifecycle_test
alembic upgrade head: done
seeded: 1 lease (2026-01-01..2026-12-31, 2 workstations)
renewal: new lease cf2e18e2-12e6-4254-95b2-77c368b9a0e4
  start_date=2027-01-01 (original end 2026-12-31 + 1 day)
  end_date=2027-12-31  monthly_rent_cents=120000
expansion: change_type=expansion before=2 after=3 amount_delta_cents=120000
termination: status=terminated days_of_use_in_termination_month=15
  workstation status history row: status=available effective_from=2026-06-16 (termination date + 1 day)
  workstation_status_as_of(ws1, 2026-06-15) = occupied
  workstation_status_as_of(ws1, 2026-06-16) = available
outbox events after the three operations: ['lease.renewed', 'lease.changed', 'lease.terminated']
row counts before failure: {'workstations': 3, 'leases': 2, 'lease_workstations': 5, 'lease_change_records': 2, 'workstation_status_history': 7, 'outbox_events': 3}
failure injected as expected: injected rule function failure
row counts after failure:  {'workstations': 3, 'leases': 2, 'lease_workstations': 5, 'lease_change_records': 2, 'workstation_status_history': 7, 'outbox_events': 3}
row-level assertion: lease/workstation/change-record/history/outbox all unchanged -> rollback verified
```

Raw output: `evidence/demo_transcript.txt`.

## 4. Acceptance criteria mapping (how to verify each AC)

| AC (order original) | Evidence |
|---|---|
| 1. 续约后新租约起租日等于原到期日次日 | `tests/test_acceptance.py::test_c1_renewal_start_equals_day_after_expiry` (asserts `start_date == end_date + 1 day`, successor link, coexistence); demo line `start_date=2027-01-01 (original end 2026-12-31 + 1 day)` |
| 2. 提前终止后对应工位在终止日次日变为空置 | `tests/test_acceptance.py::test_c2_workstation_vacant_day_after_termination` (status history row `effective_from=2026-06-16`, as-of queries occupied@06-15 / available@06-16); demo lines `workstation_status_as_of(...)` |
| 3. 任一步骤失败时整体回滚 | `tests/test_acceptance.py::test_c3_rollback_on_rule_failure` + `test_rollback_on_mid_operation_exception_change` (injected rule-function failure via HTTP; row-level counts unchanged across leases/lease_workstations/change records/status history/outbox); demo row-counts before/after identical |
