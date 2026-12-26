"""Read-only MasterDB unit, seasonal, comment_sources, and group-member resolver (v4)."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .catalog import GlossaryV4Error, domains, read_json, unit_links
from .validator import normalize_jp_key as norm

_SQLITE_HEADER = b"SQLite format 3\x00"
_PARTS_RE = re.compile(r"([^()（）]+)(?:（([^()（）]+)）|\(([^()（）]+)\))?")
_UNKNOWN_ACTOR_RE = re.compile(r"[-?？ー…\s]+|不明|未定|unknown|n/a", re.I)


def parts(name: str) -> tuple[str | None, str | None]:
    match = _PARTS_RE.fullmatch(norm(name))
    if not match:
        return None, None
    base = norm(match[1])
    suffix = norm(match[2] or match[3] or "")
    if not base or (not suffix and (match[2] or match[3])):
        return None, None
    return base, suffix


def _labels(row: Mapping[str, Any]) -> set[str]:
    return {norm(s) for s in (row["jp"], *row.get("aliases_jp", []))}


def _detect_sidecars(db_path: Path) -> list[Path]:
    found: list[Path] = []
    for suffix in ("-wal", "-shm", "-journal"):
        candidate = Path(f"{db_path}{suffix}")
        if candidate.exists() or candidate.is_symlink():
            found.append(candidate)
    return found


def _validate_readonly_db(db_path: Path) -> Path:
    raw_path = Path(db_path)
    if not raw_path.exists():
        raise GlossaryV4Error(f"Derived DB not found: {raw_path}", code="missing_db", path=str(raw_path))
    if raw_path.is_symlink() or not raw_path.is_file():
        raise GlossaryV4Error(
            f"Derived DB must be a regular file: {raw_path}",
            code="invalid_db",
            path=str(raw_path),
        )
    resolved = raw_path.resolve()
    with resolved.open("rb") as handle:
        header = handle.read(16)
    if header != _SQLITE_HEADER:
        raise GlossaryV4Error(
            f"Invalid SQLite header in derived DB: {resolved}",
            code="invalid_db",
            path=str(resolved),
        )
    sidecars = _detect_sidecars(resolved)
    if sidecars:
        names = ", ".join(p.name for p in sidecars)
        raise GlossaryV4Error(
            f"Active SQLite sidecars detected next to {resolved.name} ({names}). "
            f"Use a clean, checkpointed snapshot.",
            code="active_sidecars",
            path=str(resolved),
        )
    return resolved


def _open_readonly_db(db_path: Path) -> sqlite3.Connection:
    resolved = _validate_readonly_db(db_path)
    encoded = quote(resolved.as_posix(), safe="/:")
    conn = sqlite3.connect(f"file:{encoded}?mode=ro&immutable=1", uri=True)
    conn.execute("PRAGMA query_only = ON;")
    conn.execute("PRAGMA trusted_schema = OFF;")
    return conn


def _comment_sources(
    conn: sqlite3.Connection,
    units: dict[str, dict[str, Any]],
    chars: dict[int, dict[str, Any]],
) -> dict[str, int]:
    """Resolve dialogue-only IDs. Never manufacture cards or costume names."""

    def columns(table: str) -> set[str]:
        return {str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})")}

    owners: dict[str, int] = {}

    def link(uid: int, owner: int | None) -> None:
        if (
            owner is not None
            and str(uid) not in units
            and owner in chars
            and not chars[owner].get("members")
            and chars[owner].get("voice")
        ):
            owners[str(uid)] = owner

    if {"id", "use_type", "voice_id"} <= columns("unit_comments"):
        blocks: dict[int, list[tuple[int, int, int]]] = defaultdict(list)
        for uid, key, use, voice in conn.execute(
            "SELECT unit_id,id,use_type,voice_id FROM unit_comments WHERE target_unit_id=0 ORDER BY id"
        ):
            blocks[int(uid)].append((int(key), int(use), int(voice)))

        def matches(uid: int, slots: list[tuple[int, int]]) -> bool:
            start = uid // 100 * 1000
            return blocks.get(uid) == [
                (start + slot, 2 if voice == 6 else 1, voice) for slot, voice in slots
            ]

        primary = [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5), (11, 6)]
        for uid in blocks:
            base = uid // 100 * 100 + 1
            if uid - base not in (30, 60) or not matches(base, primary):
                continue
            slots = (
                [(13 + i, i + 1) for i in range(5)]
                if uid == base + 60
                else [(6, 1), (7, 2), (8, 3), (9, 4), (10, 5), (12, 6)]
            )
            # Reviewed homescreen.csv anomalies (pinned to PriconneRe-TL@b3b12ded):
            # Yuni omits slot 10; Chieru (School Festival) swaps slots 7/8.
            if uid == 111031:
                slots.remove((10, 5))
            elif uid == 116331:
                slots[1:3] = [(7, 3), (8, 2)]
            if matches(uid, slots):
                link(uid, units.get(str(base), {}).get("owner"))

    if {"id", "trigger", "voice_id", "time", "description"} <= columns("room_unit_comments"):
        room: dict[int, dict[int, list[Any]]] = defaultdict(dict)
        for uid, key, *row in conn.execute(
            "SELECT unit_id,id,trigger,voice_id,time,description FROM room_unit_comments"
        ):
            room[int(uid)][int(key)] = list(row)
        for uid, lines in room.items():
            if uid % 100 != 2 or len(lines) != 24:
                continue
            base = room.get(uid - 1, {})
            if not all(base.get(k - 25, [])[:3] == row[:3] for k, row in lines.items()):
                continue
            card = units.get(str(uid - 1), {})
            # BondStory_1057: Djeeta martial artist form rewrites every line.
            changed_job = (
                uid == 105702
                and card.get("jp") == "ジータ"
                and lines.get(1978, [None])[-1] == r"ジョブチェンジ！\n…叫んでも\n戻らないよ"
            )
            if changed_job or any(row[3] and base[k - 25] == row for k, row in lines.items()):
                link(uid, card.get("owner"))

        # BondStory_1328: Lyrael Christmas friendship party furniture reactions.
        if (
            room.get(132803)
            == {8709: [3, 14, 0, r"まぁ…！\nよくできていますね\nサプライズプレゼント\n…でしょうか。ふふ♪"]}
            and room.get(132804)
            == {8710: [3, 15, 0, r"ど、どうでしょう…？\n親善交流の催しに\nなりそうでしょうか…"]}
            and units.get("132801", {}).get("jp") == "ライラエル（クリスマス）"
        ):
            for uid in (132803, 132804):
                link(uid, units["132801"]["owner"])

        # Guildhouse guests and furniture, not playable units.
        for uid, name, count, cue in (
            (190901, "ネビア", 18, "幻影湖の霧を吸った"),
            (192101, "なかよしＸ　Ｍｋ―Ⅱ", 1, "ちぇるーん☆"),
            (192501, "ピップル", 12, "ぴっぷるぴっぷる♪"),
        ):
            lines = room.get(uid, {})
            hits = [eid for eid, char in chars.items() if char["jp"] == name]
            if len(hits) == 1 and len(lines) == count and any(str(r[3]).startswith(cue) for r in lines.values()):
                link(uid, hits[0])
    return owners


@dataclass(frozen=True, slots=True)
class ResolvedUnitsSnapshot:
    units: dict[str, dict[str, Any]]
    comment_sources: dict[str, int]
    comment_members: dict[str, dict[str, int]]
    unknown_suffixes: dict[str, list[str]]
    unresolved_sources: list[str]
    unresolved_dialogue: list[str]
    unresolved_targets: list[list[str]]
    missing_guidance: list[int]
    glossary_sha256: str
    db_sha256: str
    snapshot_sha256: str

    def to_raw_dict(self) -> dict[str, Any]:
        """Return exact upstream units.resolve() dict shape."""
        return {
            "comment_sources": self.comment_sources,
            "unresolved_sources": self.unresolved_sources,
            "units": self.units,
            "comment_members": self.comment_members,
            "unknown_suffixes": self.unknown_suffixes,
            "unresolved_dialogue": self.unresolved_dialogue,
            "unresolved_targets": self.unresolved_targets,
            "missing_guidance": self.missing_guidance,
        }

    def to_cache_dict(self) -> dict[str, Any]:
        return {
            "glossary_sha256": self.glossary_sha256,
            "db_sha256": self.db_sha256,
            "snapshot_sha256": self.snapshot_sha256,
            **self.to_raw_dict(),
        }

    @classmethod
    def from_cache_dict(cls, data: Mapping[str, Any]) -> ResolvedUnitsSnapshot:
        if not isinstance(data, Mapping):
            raise TypeError("Cache payload must be a mapping")
        units_raw = data["units"]
        comment_sources_raw = data["comment_sources"]
        comment_members_raw = data["comment_members"]
        unknown_suffixes_raw = data["unknown_suffixes"]
        unresolved_sources_raw = data["unresolved_sources"]
        unresolved_dialogue_raw = data["unresolved_dialogue"]
        unresolved_targets_raw = data["unresolved_targets"]
        missing_guidance_raw = data["missing_guidance"]

        if not isinstance(units_raw, Mapping) or not all(
            isinstance(k, str) and isinstance(v, Mapping) for k, v in units_raw.items()
        ):
            raise TypeError("Invalid 'units' in cache payload")
        if not isinstance(comment_sources_raw, Mapping) or any(
            isinstance(v, bool) for v in comment_sources_raw.values()
        ):
            raise TypeError("Invalid 'comment_sources' in cache payload")
        if not isinstance(comment_members_raw, Mapping) or not all(
            isinstance(m, Mapping) and not any(isinstance(e, bool) for e in m.values())
            for m in comment_members_raw.values()
        ):
            raise TypeError("Invalid 'comment_members' in cache payload")
        if not isinstance(unknown_suffixes_raw, Mapping) or not all(
            isinstance(v, list) and all(isinstance(uid, str) for uid in v)
            for v in unknown_suffixes_raw.values()
        ):
            raise TypeError("Invalid 'unknown_suffixes' in cache payload")
        if not isinstance(unresolved_sources_raw, list) or not all(
            isinstance(x, str) for x in unresolved_sources_raw
        ):
            raise TypeError("Invalid 'unresolved_sources' in cache payload")
        if not isinstance(unresolved_dialogue_raw, list) or not all(
            isinstance(x, str) for x in unresolved_dialogue_raw
        ):
            raise TypeError("Invalid 'unresolved_dialogue' in cache payload")
        if not isinstance(unresolved_targets_raw, list) or not all(
            isinstance(pair, list) and all(isinstance(x, str) for x in pair)
            for pair in unresolved_targets_raw
        ):
            raise TypeError("Invalid 'unresolved_targets' in cache payload")
        if not isinstance(missing_guidance_raw, list) or any(
            isinstance(x, bool) for x in missing_guidance_raw
        ):
            raise TypeError("Invalid 'missing_guidance' in cache payload")

        return cls(
            units={str(k): dict(v) for k, v in units_raw.items()},
            comment_sources={str(k): int(v) for k, v in comment_sources_raw.items()},
            comment_members={
                str(g): {str(t): int(e) for t, e in m.items()}
                for g, m in comment_members_raw.items()
            },
            unknown_suffixes={str(k): list(v) for k, v in unknown_suffixes_raw.items()},
            unresolved_sources=list(unresolved_sources_raw),
            unresolved_dialogue=list(unresolved_dialogue_raw),
            unresolved_targets=[list(pair) for pair in unresolved_targets_raw],
            missing_guidance=[int(x) for x in missing_guidance_raw],
            glossary_sha256=str(data.get("glossary_sha256", "")),
            db_sha256=str(data.get("db_sha256", "")),
            snapshot_sha256=str(data.get("snapshot_sha256", "")),
        )


def _compute_snapshot_sha256(raw: Mapping[str, Any]) -> str:
    payload = json.dumps(raw, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def resolve(
    db_path: Path,
    root: Path,
    *,
    glossary_sha256: str = "",
    db_sha256: str = "",
) -> ResolvedUnitsSnapshot:
    """Resolve units, seasonal variants, group members, and comment_sources against read-only DB."""
    with closing(_open_readonly_db(db_path)) as conn:
        conn.execute("BEGIN")
        return resolve_snapshot(conn, root, glossary_sha256=glossary_sha256, db_sha256=db_sha256)


def resolve_snapshot(
    conn: sqlite3.Connection, root: Path, *, glossary_sha256: str, db_sha256: str
) -> ResolvedUnitsSnapshot:
    """Reuse the caller's pinned read transaction without a cache or another database open."""
    raw = _resolve_conn(conn, Path(root))
    snap_sha = _compute_snapshot_sha256(raw)
    return ResolvedUnitsSnapshot(
        units=raw["units"],
        comment_sources=raw["comment_sources"],
        comment_members=raw["comment_members"],
        unknown_suffixes=raw["unknown_suffixes"],
        unresolved_sources=raw["unresolved_sources"],
        unresolved_dialogue=raw["unresolved_dialogue"],
        unresolved_targets=raw["unresolved_targets"],
        missing_guidance=raw["missing_guidance"],
        glossary_sha256=glossary_sha256,
        db_sha256=db_sha256,
        snapshot_sha256=snap_sha,
    )


def _resolve_conn(conn: sqlite3.Connection, root: Path) -> dict[str, Any]:
    files = domains("characters", "units", "variants", root=root)
    refs, exceptions = unit_links(files["units"], files["characters"])
    chars = {r["id"]: r for r in files["characters"] if r.get("status", "active") == "active"}
    variants: dict[str, str] = {}
    for row in files["variants"]:
        if row.get("status", "active") == "active":
            for key in _labels(row):
                if variants.setdefault(key, row["en"]) != row["en"]:
                    raise GlossaryV4Error(f"Ambiguous suffix {key!r}", code="ambiguous_suffix")

    rows = {
        str(uid): (str(name or ""), str(kana or "").strip(), str(actor or "").strip())
        for uid, name, kana, actor in conn.execute(
            """
            SELECT d.unit_id, d.unit_name, d.kana, p.voice
            FROM unit_data d LEFT JOIN unit_profile p USING(unit_id)
            ORDER BY d.unit_id
            """
        )
    }
    dialogue: set[str] = set()
    for table in ("unit_comments", "room_unit_comments"):
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            dialogue.update(str(r[0]) for r in conn.execute(f"SELECT DISTINCT unit_id FROM {table}"))
    targets: set[tuple[str, str]] = set()
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='unit_comments'").fetchone():
        targets = {
            (str(group), str(target))
            for group, target in conn.execute(
                "SELECT DISTINCT unit_id, target_unit_id FROM unit_comments WHERE target_unit_id > 0"
            )
        }

    missing = (set(refs) | set(exceptions)) - rows.keys()
    if missing:
        raise GlossaryV4Error(f"Missing reviewed units in DB: {sorted(missing)}", code="missing_reviewed_units")

    candidates: dict[str, set[int]] = defaultdict(set)
    spellings: dict[str, set[str]] = defaultdict(set)
    for eid, row in chars.items():
        for key in _labels(row):
            spellings[key].add(row["en"])
            if (
                row.get("subtype") in {"avatar_name", "short_name"}
                and "entity_id" not in row
                and not row.get("members")
            ):
                candidates[key].add(eid)

    groups = {key for row in chars.values() if row.get("members") for key in _labels(row)}
    anchors: dict[int, str] = {}
    for uid, eid in refs.items():
        name = rows[uid][0]
        base, _suffix = parts(name)
        forms = _labels(chars[eid])
        if not base or (norm(name) not in forms and base not in forms):
            raise GlossaryV4Error(f"Changed reference {uid}: {name}", code="changed_reference")
        anchors[eid] = uid
        if chars[eid].get("subtype") in {"avatar_name", "short_name"} and not chars[eid].get("members"):
            candidates[base].add(eid)

    # Reviewed Little Lyrical target aliases when exact cards are absent.
    alternate = {
        ("180801", "120402"): ("120401", "ミミ"),
        ("180801", "120602"): ("120601", "キョウカ"),
    }
    members: dict[str, dict[str, int]] = defaultdict(dict)
    room_members: dict[str, int] = {}
    subcards = {target for _, target in targets}
    for group, target in sorted(targets):
        group_row = chars.get(refs.get(group, -1), {})
        card, expected = alternate.get((group, target), (target, None))
        if target in rows:
            card = target
        if not group_row.get("members") or card not in rows or card in exceptions:
            continue
        base, suffix = parts(rows[card][0])
        if expected and base != expected:
            continue
        if suffix not in _labels(group_row) and not (group == "180801" and suffix == "リトルリリカル"):
            continue
        matches = [eid for eid in group_row["members"] if base in _labels(chars[eid])]
        if len(matches) != 1 or refs.get(card, matches[0]) != matches[0]:
            continue
        eid = matches[0]
        if eid in anchors and rows[card][1] and rows[card][1] == rows[anchors[eid]][1]:
            members[group][target] = eid
            subcards.add(card)
            room_members[card] = eid

    target_sets: dict[str, set[str]] = defaultdict(set)
    for group, target in targets:
        target_sets[group].add(target)
    for group, cards in target_sets.items():
        if group in rows or len(cards) < 2:
            continue
        matches_map = [
            mapping
            for uid, mapping in members.items()
            if uid in refs
            and cards == target_sets[uid] == mapping.keys()
            and set(mapping.values()) == set(chars[refs[uid]]["members"])
        ]
        if len(matches_map) == 1:
            members[group] = matches_map[0].copy()

    def evidence(uid: str) -> tuple[str, str] | None:
        _, kana, actor = rows[uid]
        if kana and actor and not _UNKNOWN_ACTOR_RE.fullmatch(actor):
            return kana, actor
        return None

    def identify(uid: str, base: str | None, suffix: str | None) -> tuple[int | None, str]:
        if uid in refs:
            return refs[uid], "reference"
        if uid in room_members:
            return room_members[uid], "group member"
        if not base or not suffix:
            return None, "no valid variant"
        if uid in subcards or suffix in groups or suffix == "リトルリリカル":
            return None, "possible group"
        if not evidence(uid):
            return None, "missing kana or actor"
        choices = candidates[base]
        if not choices or any(i not in anchors or not evidence(anchors[i]) for i in choices):
            return None, "missing reference evidence"
        hits = [i for i in choices if evidence(anchors[i]) == evidence(uid)]
        if len(hits) != 1:
            return None, "ambiguous" if hits else "kana or actor mismatch"
        return hits[0], "variant"

    result: dict[str, dict[str, Any]] = {}
    unknown: dict[str, list[str]] = defaultdict(list)
    for uid, (name, kana, actor) in rows.items():
        if uid in exceptions:
            item = exceptions[uid]
            result[uid] = {
                "owner": item["owner"],
                "display": item["display_en"],
                "reason": "exception",
            }
            continue
        base, suffix = parts(name)
        owner, reason = identify(uid, base, suffix)
        display = next(iter(spellings[base])) if base and len(spellings[base]) == 1 else None
        if owner and norm(name) in _labels(chars[owner]):
            display = chars[owner]["en"]
        elif suffix and suffix not in variants:
            unknown[suffix].append(uid)
            display = None
        elif suffix and display:
            display += f" ({variants[suffix]})"
        display_issue = None if display else ("unknown suffix" if suffix in unknown else "unknown or ambiguous base")
        result[uid] = {
            "owner": owner,
            "display": display,
            "reason": reason,
            "display_issue": display_issue,
            "reference": anchors.get(owner) if owner is not None else None,
            "jp": name,
            "kana": kana,
            "actor": actor,
        }

    sources = _comment_sources(conn, result, chars)
    return {
        "comment_sources": sources,
        "unresolved_sources": sorted(dialogue - result.keys() - members.keys() - sources.keys()),
        "units": result,
        "comment_members": dict(members),
        "unknown_suffixes": dict(unknown),
        "unresolved_dialogue": sorted(
            uid for uid in dialogue & result.keys() if result[uid]["owner"] is None and uid not in exceptions
        ),
        "unresolved_targets": sorted(
            [group, target]
            for group, target in targets
            if group in refs and chars[refs[group]].get("members") and target not in members.get(group, {})
        ),
        "missing_guidance": sorted(
            {
                int(r["owner"])
                for uid, r in result.items()
                if uid in dialogue
                and r["owner"]
                and not chars[r["owner"]].get("members")
                and not chars[r["owner"]].get("voice")
            }
        ),
    }


def changes(previous: Mapping[str, Any], current: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    before, after = previous["units"], current["units"]
    return {
        uid: {"before": before.get(uid), "after": after.get(uid)}
        for uid in sorted(before.keys() | after.keys())
        if before.get(uid) != after.get(uid)
    }


def write_units_resolve_report(
    snapshot: ResolvedUnitsSnapshot,
    reports_dir: Path,
    *,
    diff_changes: Mapping[str, Any] | None = None,
) -> tuple[Path, Path]:
    out_dir = Path(reports_dir) / "glossary_v4"
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / "units_resolve_report.json"
    md_path = out_dir / "units_resolve_report.md"

    payload = snapshot.to_cache_dict()
    if diff_changes is not None:
        payload["changes"] = dict(diff_changes)
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        "# Glossary v4 Unit Resolution Report",
        "",
        f"- **Glossary Tree SHA-256:** `{snapshot.glossary_sha256}`",
        f"- **MasterDB SHA-256:** `{snapshot.db_sha256}`",
        f"- **Resolved Snapshot SHA-256:** `{snapshot.snapshot_sha256}`",
        f"- **Units:** {len(snapshot.units):,} | **Comment Sources:** {len(snapshot.comment_sources):,} | **Comment Member Groups:** {len(snapshot.comment_members):,}",
        f"- **Unknown Suffixes:** {len(snapshot.unknown_suffixes):,} | **Unresolved Sources:** {len(snapshot.unresolved_sources):,} | **Unresolved Dialogue:** {len(snapshot.unresolved_dialogue):,} | **Unresolved Targets:** {len(snapshot.unresolved_targets):,} | **Missing Guidance:** {len(snapshot.missing_guidance):,}",
        "",
    ]
    if snapshot.unknown_suffixes:
        lines.append("## Unknown Costume Suffixes (Review Once Per Suffix)")
        for suf, uids in sorted(snapshot.unknown_suffixes.items()):
            lines.append(f"- `{suf}`: {', '.join(uids)}")
        lines.append("")
    if diff_changes:
        lines.append(f"## Changes Since Prior Snapshot ({len(diff_changes)} units)")
        for uid in sorted(diff_changes)[:30]:
            lines.append(f"- `{uid}`")
        lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8")
    return json_path, md_path


def load_or_build_resolved_snapshot(
    db_path: Path,
    glossary_root: Path,
    *,
    cache_dir: Path,
    glossary_sha256: str,
    db_sha256: str,
    reports_dir: Path | None = None,
) -> ResolvedUnitsSnapshot:
    """Load cached ResolvedUnitsSnapshot for exact (glossary_sha256, db_sha256), else rebuild & cache."""
    # Enforce immutable/no-sidecar DB contract even on cache-hit path so uncheckpointed WAL frames
    # cannot alias an unchanged main-file db_sha256 cache key.
    _validate_readonly_db(db_path)

    cdir = Path(cache_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    cache_file = cdir / f"resolved_units_{glossary_sha256[:12]}_{db_sha256[:12]}.json"
    if cache_file.is_file():
        try:
            cached = read_json(cache_file, max_bytes=32 * 1024 * 1024)
        except GlossaryV4Error:
            cached = None
        if (
            isinstance(cached, dict)
            and cached.get("glossary_sha256") == glossary_sha256
            and cached.get("db_sha256") == db_sha256
        ):
            try:
                candidate = ResolvedUnitsSnapshot.from_cache_dict(cached)
                valid_candidate = bool(
                    candidate.snapshot_sha256
                    and _compute_snapshot_sha256(candidate.to_raw_dict()) == candidate.snapshot_sha256
                )
            except (AttributeError, KeyError, TypeError, ValueError):
                candidate = None
                valid_candidate = False
            if candidate is not None and valid_candidate:
                return candidate

    # Find most recent valid prior snapshot (excluding any tampered/invalid target cache_file) for diff reporting
    previous_raw: dict[str, Any] | None = None
    existing_caches = sorted(cdir.glob("resolved_units_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for prev_file in existing_caches:
        if prev_file == cache_file:
            continue
        try:
            prev_obj = read_json(prev_file, max_bytes=32 * 1024 * 1024)
            if isinstance(prev_obj, dict) and "units" in prev_obj:
                prev_snap = ResolvedUnitsSnapshot.from_cache_dict(prev_obj)
                if prev_snap.snapshot_sha256 and _compute_snapshot_sha256(prev_snap.to_raw_dict()) == prev_snap.snapshot_sha256:
                    previous_raw = prev_snap.to_raw_dict()
                    break
        except (GlossaryV4Error, AttributeError, KeyError, TypeError, ValueError):
            continue

    snap = resolve(db_path, glossary_root, glossary_sha256=glossary_sha256, db_sha256=db_sha256)
    tmp_path = cdir / f".tmp_{cache_file.name}"
    tmp_path.write_text(
        json.dumps(snap.to_cache_dict(), ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp_path.replace(cache_file)

    if reports_dir is not None:
        diff_map = changes(previous_raw, snap.to_raw_dict()) if previous_raw is not None else None
        write_units_resolve_report(snap, reports_dir, diff_changes=diff_map)
    return snap
