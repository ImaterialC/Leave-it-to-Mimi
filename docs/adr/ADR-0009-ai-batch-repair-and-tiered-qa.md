# ADR-0009: Zero-Budget AI Batch Tolerance, Micro-Repair, and Tiered QA

- **Status:** Proposed (RFC-0001)
- **Context:** Running at $0 paid API cost via official web UIs (Gemini Pro, ChatGPT, Qwen) means occasional single-entry tag errors or outer ```` ```json ```` Markdown fences happen, and running all lines through three AIs burns maintainer time and free quotas.
- **Decision:**
  1. Cap batches at 30–80 entries AND `<= 12,000` JP chars; support file packs and Windows UTF-16LE clipboard (`ctypes`).
  2. Deterministically strip at most one outer ```` ```json ```` fence; enforce strict 7-Gate validation (including duplicate-key JSON rejection, exact ID parity, tag/placeholder invariance, visible UI length, and numeric checks).
  3. On partial validation failure, stage passing entries and generate a surgical `repair_prompt.md` for failed entries only (max 2 retries before manual edit).
  4. Use tiered QA: Gemini Pro (Draft) -> ChatGPT (Primary QA) -> Qwen (Escalation only for flagged/disputed entries) -> Human (`mimi approve`).
- **Consequences:** Maximizes free-quota throughput without ever weakening deterministic safety gates or allowing unreviewed AI edits into state.
