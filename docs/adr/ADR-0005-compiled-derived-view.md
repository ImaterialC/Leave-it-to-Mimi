# ADR-0005: Model `COMPILED` as a Derived SQL View

- **Status:** Proposed (RFC-0001)
- **Context:** Overwriting a stored `APPROVED` status with `COMPILED` destroys approval state semantics during recompiles, staging dry-runs, or PR rollbacks.
- **Decision:** Keep `APPROVED` as the terminal human-controlled status on `entry_work`. Expose `COMPILED` via a derived SQL view (`v_compiled`) joining active `APPROVED` current-source entries against `compile_items` of the latest `OK` compile run.
- **Consequences:** Recompiling, auditing, or rolling back staging output never mutates or corrupts human approval history while preserving full `NEW -> DRAFTED -> REVIEWED -> APPROVED -> COMPILED` observability.
