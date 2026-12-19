# Dashboard Architecture

The active Dashboard direction is PostgreSQL-first.

## Runtime Direction

- PostgreSQL assets are the active runtime query path.
- Metabase is historical-only and must not be used as the default path for new production Dashboard work.
- New Dashboard work should prefer PostgreSQL semantic, mart, and API-layer assets.

## Data Flow

```text
b_class raw -> semantic -> mart -> api -> backend router -> frontend
```

## Layer Ownership

- `b_class`: raw collected data
- `sql/semantic/`: standardization and normalization
- `sql/mart/`: reusable aggregates
- `sql/api_modules/`: page-module query contracts
- `backend/domains/business/routers/dashboard_api_postgresql.py`: backend route entrypoint
- `frontend/src/api/`: frontend API access

## Rules

- Do not add new production Dashboard dependencies on Metabase when equivalent PostgreSQL assets exist.
- Keep SQL assets idempotent and re-runnable.
- Prefer existing semantic and mart layers before adding page-specific SQL.
- Keep page-facing contracts in the API layer stable and explicit.
- **State-type metrics must not accept period parameters** (2026-12-19). A metric
  that answers "what is the state right now" (for example the inventory backlog
  module) must be built on the state layer (`mart.inventory_state`) and must not
  carry a `snapshot_date`; filtering it by a period collapses the rows to zero.
  Reference implementation: `sql/mart/inventory_backlog_current.sql` plus
  `backend/services/inventory/backlog_current_service.py`.
