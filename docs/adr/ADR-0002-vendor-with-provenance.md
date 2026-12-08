# ADR-0002: Vendor Adapted Upstream Slices with Provenance

- **Status:** Updated (Rev 2 — Upstream Inspection Pin Correction)
- **Context:** Proven logic exists in `ImaterialC/Kyouka-Asset-Explorer-Beta` (`86e58796`, v1.0.109) and `ImaterialC/Misora-Editor` (`29dc964`). Code inspection confirmed that Misora's `core/security.py` implements Windows DPAPI secret encryption (unused by Mimi), whereas atomic UTF-8 writes live in Misora `core/text_encoding.py` and reparse/symlink/URI guards live in Kyouka `src/coneshell_v3.py`.
- **Decision:** Port and adapt only verified minimal slices into `src/mimi/` with exact upstream repo, file path, pinned commit hash, and adaptation summary recorded in `VENDOR.md`. Never import sibling repositories at runtime or rely on Git submodules.
- **Consequences:** Mimi runs 100% standalone on any Python 3.12 environment, dual-OS CI passes without sibling checkouts, and Kyouka integrates strictly via Mimi's versioned CLI subprocess contract.
