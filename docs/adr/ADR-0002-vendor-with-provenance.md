# ADR-0002: Vendor Adapted Upstream Slices with Provenance

- **Status:** Proposed (RFC-0001)
- **Context:** Proven logic already exists in `ImaterialC/Kyouka-Asset-Explorer-Beta` (v1.0.109) and `ImaterialC/Misora-Editor`.
- **Decision:** Port and adapt thin, minimal slices into `src/mimi/` with explicit upstream repository, commit hash, and diff notes recorded in `VENDOR.md`. Never import sibling repositories at runtime or rely on Git submodules.
- **Consequences:** Mimi runs 100% standalone on any Python 3.12 environment, Windows/Ubuntu CI passes without private cross-repo checkouts, and Kyouka integrates strictly via Mimi's versioned CLI subprocess contract.
