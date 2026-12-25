# Glossary v3 Extraction Naming Candidates & Shared-Key Exposure Report

- **Profile:** `v3-safe-external-1` (schema 3, contract rev 1)
- **Glossary SHA-256:** `fb7472bb60d43ba0aaa6f7ff215fd32af1d622d6248170a9bec560067f2eb2a5`
- **Source DB SHA-256:** `5164c01fdeec1a51c524943aef17fb76d9bc6239ea418fd9446dc2791333c562` (version `10071810`)
- **Total Deterministic Name Entries:** 1,183
- **Resolved Candidates:** 1,113 | **Unresolved:** 70
- **Reserved from LLM Workpack:** 1,111 | **Requires Manual Review:** 72
- **Shared Keys with Non-Name Exposure:** 364 (6,565 other occurrences)
- **Candidate EN Conflicts:** 0 | **Identity Ambiguity Keys:** 0

## Coverage by Table

| Table | Total | Resolved | Unresolved |
|---|---:|---:|---:|
| `unit_background` | 356 | 304 | 52 |
| `unit_data` | 465 | 447 | 18 |
| `unit_profile` | 362 | 362 | 0 |

## Override Applicability

| Applicability | Count |
|---|---:|
| `applied_lexical_match` | 4 |
| `authoritative_non_playable_unit` | 12 |
| `authoritative_unit_override` | 2 |
| `not_applicable` | 1,164 |
| `withheld_surface_mismatch` | 1 |

## Discrepancies by Kind

| Kind | Severity | Count |
|---|---|---:|
| `en_mismatch_with_unit_data` | `review` | 1 |
| `jp_diff_en_agree` | `informational` | 6 |
| `missing_unit_data` | `review` | 1 |
| `override_withheld` | `review` | 1 |
| `unresolved_non_playable_unit_data` | `review` | 18 |
| `unresolved_secondary_field` | `review` | 52 |

## Non-Name Shared-Key Exposure Breakdown

| Target Table.Field | Occurrences |
|---|---:|
| `caravan_buddy.name` | 96 |
| `caravan_navi_comment.character_name` | 47 |
| `dear_story_detail.sub_title` | 1 |
| `emblem_data.emblem_name` | 356 |
| `event_navi_comment.character_name` | 5,946 |
| `seven_navi_comment.character_name` | 85 |
| `story_detail.sub_title` | 1 |
| `story_detail.title` | 1 |
| `unit_enemy_data.unit_name` | 31 |
| `unit_profile.race` | 1 |
