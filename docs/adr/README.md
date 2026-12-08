# Architecture Decision Records (ADRs)

All foundational design forks locked prior to Stage 1 implementation for `ImaterialC/Leave-it-to-Mimi`.

| ID | Title | Status | Summary |
| :--- | :--- | :--- | :--- |
| [ADR-0001](ADR-0001-sqlite-ssot.md) | Canonical State Storage | Proposed | Single local SQLite DB (`mimi_state.sqlite3`) as SSOT; JSONL strictly for regenerable exports/backups |
| [ADR-0002](ADR-0002-vendor-with-provenance.md) | Upstream Code Reuse | Proposed | Vendor thin adapted slices from Kyouka & Misora with `VENDOR.md` provenance; zero runtime cross-repo imports |
| [ADR-0003](ADR-0003-identity-and-versioning.md) | Identity, Versioning & `raw_text`/`key_text` | Proposed | Byte-identical Kyouka `entry_id` + immutable `source_version_id` + `context_sha256` + `raw_text`/`key_text` split |
| [ADR-0004](ADR-0004-derived-v1-first.md) | Master DB Adapter Ordering | Proposed | Implement and verify `derived_v1` (`master_cdb_derived.db`) first; add `master_v1` as a separate verified adapter |
| [ADR-0005](ADR-0005-compiled-derived-view.md) | `COMPILED` as Derived SQL View | Proposed | Keep stored `APPROVED` state intact; compute `COMPILED` via SQL view over `APPROVED ⋈ latest OK compile_items` |
| [ADR-0006](ADR-0006-priconnere-seeding-policy.md) | `PriconneRe-TL` Seeding Policy | Proposed | Anomaly-free exact matches seed as `PRICONNERE_SEED` with explicit human `--clean-only` promotion; anomalies seed `FLAGGED` |
| [ADR-0007](ADR-0007-xuat-codec-and-double-slash.md) | XUAT Codec Parity & `//` Guard | Proposed | Exact `TextHelper.cs` + `PriconneRe-TL` fork parity; literal keys only (ban `r:`/`sr:`); hard-block `//` until fork round-trip is proven |
| [ADR-0008](ADR-0008-global-collision-gate.md) | Four-Class Global Collision Gate | Proposed | Aggregate Mimi + unmanaged `PriconneRe-TL`; consolidate Class A to `Shared/`; hard-block Classes B/C/D with zero `--force` |
| [ADR-0009](ADR-0009-ai-batch-repair-and-tiered-qa.md) | AI Batch Repair & Tiered QA | Proposed | Strip at most one outer ```` ```json ```` fence; surgical micro-repair for failed entries; Gemini -> ChatGPT -> Qwen on escalation only |
| [ADR-0010](ADR-0010-stdlib-and-hygiene.md) | Stdlib-Only Core & Repo Hygiene | Proposed | Python 3.12 stdlib-only core (`pytest`/`hypothesis`/`ruff` dev-only); CI blocks binaries, >1MB files, and raw JP literals |
