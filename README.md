# Lease Renewal, Change and Termination API

Member space platform S2-SPACE-007: lease renewal / expansion-reduction / early
termination with single-transaction semantics, outbox events and
rule-function-only amounts.

All data is fictional; no real personal or enterprise information appears
anywhere; no client name.

## What is inside

| Path | Content |
|---|---|
| `src/lease_lifecycle/models.py` | ORM models: leases, workstations, lease_workstations (half-open daterange exclusion constraint), lease_change_records, workstation_status_history, outbox_events |
| `src/lease_lifecycle/rules.py` | Pricing rule function stubs — the ONLY place amounts are computed (S1-RULE swap point) |
| `src/lease_lifecycle/service.py` | Renewal / change / termination operations; each commits lease writes, workstation links, change records, status history and outbox events in ONE transaction |
| `src/lease_lifecycle/routes.py` | FastAPI routes + `create_app()` factory |
| `src/lease_lifecycle/schemas.py` | Pydantic request/response models |
| `src/lease_lifecycle/db.py` | Engine/session factory; configuration comes from `DATABASE_URL` env var only |
| `migrations/` | Alembic migration 0001 (all business tables carry id(UUID)/org_id/site_id/created_at/created_by/updated_at/deleted_at; amounts are integer cents) |
| `tests/` | Acceptance criteria (AC1-AC3), edge cases, DB-level constraint test |
| `scripts/demo.py` | Scripted demo used for the verification transcript |
| `verification_log.md` | Real commands + raw output on PostgreSQL 16 |

## Integration points (stubs per the order's unified conventions)

| Dependency | Order ref | Stub shape | Swap point |
|---|---|---|---|
| S1-RULE pricing rules | 【依赖】无（可先用接口桩或 mock） | `compute_renewal_terms`, `compute_change_amount_delta`, `compute_termination_days_of_use` | replace bodies in `src/lease_lifecycle/rules.py`; service/route layers never compute amounts |
| Sibling lease/workstation tickets | Stage ii 空间与租约 | `Lease`, `Workstation`, `LeaseWorkstation` models stand in for the shared schema | swap `models.py` for the shared models; columns are the unified audit set |
| Outbox consumers | downstream modules | rows in `outbox_events` (`lease.renewed`, `lease.changed`, `lease.terminated`), `published_at` NULL until dispatched | add a dispatcher that flips `published_at` |

## 口径说明 (documented interpretation choices)

- **Renewal terms**: copied from the original lease by the rule function unless
  the request overrides `monthly_rent_cents` / `term_months`. New lease start =
  original `end_date + 1 day` (half-open daterange: contiguity is legal; the
  `EXCLUDE ... gist` constraint on `lease_workstations` blocks any real overlap).
  A lease can have exactly one successor (`uq_lease_single_successor`); renewing
  an already-renewed or terminated lease returns 409.
- **Expansion/reduction**: added seats join as `vacant` (allocated, not yet in
  use — no occupied history row until a real occupancy transition); removing a
  currently `occupied` seat is rejected with the conflicting id list (409).
  A change with equal added/removed counts is classified `reassignment`
  (internal value of `lease_change_records.change_type`).
- **Early termination**: termination date + reason required; dates outside
  `[lease.start_date, lease.end_date]` are rejected (409). The workstation
  stays occupied through the termination day and becomes vacant from
  `termination_date + 1 day`: the `lease_workstations` daterange is shrunk to
  `[start, termination+1)` (DB-level: the seat is immediately leasable by a
  successor lease from that day, enforced by the exclusion constraint) and a
  status history row records `available` with that effective date. The
  `workstations.status` snapshot flips to `available` once the effective date
  has arrived. Days of use in the termination month = from
  `max(lease start, 1st of month)` through the termination date, inclusive —
  computed ONLY by the rule function. A termination date in the future leaves
  the lease `expiring` (scheduled release recorded); one after the term ended
  is rejected (409).
- **Transactions**: each lifecycle operation runs inside `with session.begin()`;
  any failure rolls back lease rows, workstation links, change records, status
  history and outbox events together (row-level verified by tests). The
  mutation endpoints accept an optional `X-Acting-User: <uuid>` header that is
  written to the `created_by` audit column; the production auth layer maps to
  it.

## Running

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # Linux/macOS: .venv/bin/python
export DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5433/lease_lifecycle_test
.venv/Scripts/python -m alembic upgrade head
.venv/Scripts/python -m uvicorn --factory lease_lifecycle.routes:create_app --port 8000
```

Note on the exclusion constraint: it uses `EXCLUDE USING gist` and therefore
requires the `btree_gist` extension, which migration 0001 installs itself with
`CREATE EXTENSION IF NOT EXISTS btree_gist`. `btree_gist` ships with every
standard PostgreSQL distribution as part of contrib — including the EDB
binaries used for the recorded verification (PostgreSQL 16.9) — so no extra
package installation is needed.

## Testing

```bash
export DATABASE_URL=postgresql+psycopg://postgres@127.0.0.1:5433/lease_lifecycle_test
.venv/Scripts/python -m pytest -v
```

Tests run against a real PostgreSQL 16 database (schema created by
`alembic upgrade head`, never create_all). See `verification_log.md` for the
recorded run on PostgreSQL 16.9.
