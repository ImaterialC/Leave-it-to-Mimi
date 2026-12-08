# Architecture Decision Records (ADRs)

All foundational design forks locked prior to Stage 1 implementation for `ImaterialC/Leave-it-to-Mimi` (updated for PR #1 red-team audit findings).

| ID | Title | Status | Summary |
| :--- | :--- | :--- | :--- |
| [ADR-0001](ADR-0001-sqlite-ssot.md) | Canonical State Storage & Fail-Closed Quarantine | Updated (Rev 2) | Single local SQLite DB (`WAL`, `busy_timeout=5000`, Exit `8` contention); `?mode=rw` open; Windows-safe close + atomic main+sidecar `.corrupt.<UTC>.bak` quarantine |
| [ADR-0002](ADR-0002-vendor-with-provenance.md) | Upstream Code Reuse | Updated (Rev 2) | Vendor thin adapted slices from Kyouka (`86e58796`) & Misora (`29dc964`) with `VENDOR.md` provenance; zero runtime cross-repo imports |
| [ADR-0003](ADR-0003-identity-and-versioning.md) | Identity, Versioning & `raw_text`/`key_text` | Updated (Rev 2) | Byte-identical Kyouka `entry_id`; `source_sha256 = SHA-256(key_text)`; `UNIQUE(entry_id, key_text)`; composite FKs; explicit `CONTEXT_CHANGED` demotion |
| [ADR-0004](ADR-0004-derived-v1-first.md) | Master DB Adapter Ordering | Proposed | Implement and verify `derived_v1` (`master_cdb_derived.db`) first; add `master_v1` as a separate verified adapter |
| [ADR-0005](ADR-0005-compiled-derived-view.md) | `COMPILED` as Derived SQL View | Updated (Rev 2) | Keep stored `APPROVED` state intact; compute `v_compiled` joining latest `OK` `compile_items` pinned to exact `selected_revision_id` + `source_version_id` + `context_sha256` |
| [ADR-0006](ADR-0006-priconnere-seeding-policy.md) | `PriconneRe-TL` Seeding Policy | Updated (Rev 2) | Clean seeds must pass full 7-Gate validator to enter `REVIEWED`; explicit human `--clean-only` promotes `REVIEWED -> APPROVED` with spot-check; anomalies seed `FLAGGED` |
| [ADR-0007](ADR-0007-xuat-codec-and-double-slash.md) | XUAT Codec Parity, `\uXXXX`, `%3D` & `//` Guard | Updated (Rev 2) | Fork-pinned `ReadTranslationLineAndDecode` (`utf-8-sig`, `\uXXXX`, inline `//`); hard-block `//`, `%3D`, `r:`/`sr:` at compile (Exit `7`) |
| [ADR-0008](ADR-0008-global-collision-gate.md) | Four-Class Global Collision Gate | Updated (Rev 2) | Loader-faithful `.txt`/`.zip` discovery (excl. `*resizer.txt`, `*.bak2`); 4-form whitespace Class C over `Mimi ∪ external_keys`; deterministic order `B -> C -> D -> A`; zero `--force` |
| [ADR-0009](ADR-0009-ai-batch-repair-and-tiered-qa.md) | AI Batch Repair & Tiered QA | Proposed | Strip at most one outer ```` ```json ```` fence; surgical micro-repair for failed entries; Gemini -> ChatGPT -> Qwen on escalation only |
| [ADR-0010](ADR-0010-stdlib-and-hygiene.md) | Stdlib-Only Core & Repo Hygiene | Updated (Rev 2) | Python 3.12 stdlib-only core (`pytest`/`hypothesis`/`ruff` dev-only); CI blocks binaries/`>1 MiB` repo-wide and raw JP literals across `src/`, `tests/`, `scripts/`, `config/` |
