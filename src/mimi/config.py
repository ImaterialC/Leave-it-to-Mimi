"""Configuration loader for Leave-it-to-Mimi."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from mimi.glossary.catalog import GLOSSARY_PROFILE_V4


def repo_root() -> Path:
    """Return the Leave-it-to-Mimi project root directory."""
    return Path(__file__).resolve().parents[2]


_MASTERY = {"unit_role_mastery_slot_data.name", "item_data.item_name", "item_data.description"}
_ATOM_FIELDS = {
    "effect": _MASTERY,
    "role": _MASTERY | {"knight_mission_data.description", "labyrinth_summon_unit.name"},
    "heading": {"unit_enemy_data.comment", "enemy_comment_override.comment"},
}
_ATOM_IDS = {
    "role": "attacker breaker buffer debuffer booster healer tank jammer".split(),
    "effect": (
        "atk_up critical_up damage_dealt_up normal_attack_boost critical_damage_up hp_up "
        "physical_def_up magic_def_up buff_boost debuff_boost tp_charge healing_boost "
        "status_ailment_resistance status_ailment_accuracy"
    ).split(),
    "heading": "physical magic special_effects skill_1 skill_2 skill_3 union_burst".split(),
}
_WIDTH = {n: n - 0xFEE0 for n in range(0xFF01, 0xFF5F)}


def atom_view(value: str) -> str:
    return re.sub(r"[ \t　]+", " ", value.translate(_WIDTH)).strip(" ")


@dataclass(frozen=True, slots=True)
class Lexicon:
    digest: str
    forms: dict[tuple[str, str, str], str | int]
    error: str = ""

    def lookup(self, field: str, kind: str, jp: str) -> str | int | None:
        return self.forms.get((field, kind, atom_view(jp)))

    def scoped(self, entries) -> Lexicon:
        """Reserve v4 spellings even when a width or space variant was declared."""
        reserved = {}
        for term in entries:
            if term.get("status", "active") == "active":
                for jp in (term.get("jp"), *(term.get("aliases_jp") or ())):
                    if jp:
                        reserved.setdefault(atom_view(jp), []).append(term)
        forms = {}
        blocked = set()
        for key, form in self.forms.items():
            owners = reserved.get(key[2], [])
            if isinstance(form, int):
                if len(owners) != 1 or owners[0].get("id") != form or not owners[0].get("en"):
                    blocked.add(key[2])
                    continue
                form = owners[0]["en"]
            elif owners:
                # Allow when Glossary v4 unambiguously agrees with the lexicon atom's English form.
                # Still fail closed on any spelling conflict or ambiguous multi-owner match.
                active_ens = {
                    str(o.get("en") or "").strip()
                    for o in owners
                    if str(o.get("en") or "").strip()
                }
                if len(active_ens) != 1 or next(iter(active_ens)) != form:
                    blocked.add(key[2])
                    continue
            forms[key] = form
        if blocked:
            logging.getLogger(__name__).warning("Disabled %d contested or missing v4 atoms", len(blocked))
        return Lexicon(self.digest, forms, self.error)


def _unique_keys(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ValueError(f"duplicate lexicon key {name}")
        result[name] = value
    return result


@lru_cache(maxsize=4)
def _parse_lexicon(raw: bytes) -> Lexicon:
    data = json.loads(raw.decode("utf8"), object_pairs_hook=_unique_keys)
    if (not isinstance(data, dict) or set(data) != {"schema_version", "content_revision", "entries"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["content_revision"], str) or not data["content_revision"].strip()
            or not isinstance(data["entries"], list)):
        raise ValueError("unsupported lexicon header")
    required = {f"{kind}.{key}" for kind, keys in _ATOM_IDS.items() for key in keys}
    forms = {}
    seen = set()
    for entry in data["entries"]:
        name = entry["id"]
        kind = entry["type"]
        ref = name == "heading.union_burst"
        form = "v4_id" if ref else "en"
        if (set(entry) != {"id", "type", "jp", "aliases", "contexts", form}
                or name not in required or not name.startswith(kind + ".")
                or not isinstance(entry["contexts"], list) or not entry["contexts"]
                or len(set(entry["contexts"])) != len(entry["contexts"])
                or not set(entry["contexts"]) <= _ATOM_FIELDS[kind]
                or not isinstance(entry["aliases"], list)):
            raise ValueError(f"invalid atom or context {name}")
        required.remove(name)
        value = entry[form]
        if ref:
            if type(value) is not int or value != 4007:
                raise ValueError("unknown v4 reference")
        elif not isinstance(value, str) or not re.fullmatch(r"[A-Za-z]+(?: [A-Za-z0-9]+)*", value):
            raise ValueError(f"invalid English form {name}")
        for jp in [entry["jp"], *entry["aliases"]]:
            if (not isinstance(jp, str) or not jp or jp.strip() != jp or not jp.isprintable()
                    or atom_view(jp) in seen):
                raise ValueError(f"empty or overlapping surface {name}")
            seen.add(atom_view(jp))
            for field_name in entry["contexts"]:
                forms[field_name, kind, atom_view(jp)] = value
    if required:
        raise ValueError(f"missing atoms {sorted(required)}")
    return Lexicon(hashlib.sha256(raw).hexdigest(), forms)


def load_lexicon(path: Path | None = None) -> Lexicon:
    raw = b""
    try:
        raw = (path or repo_root() / "config/mimi_lexicon.json").read_bytes()
        # Bind the same UTF-8 content on LF and CRLF checkouts, including disabled lexicons.
        raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        return _parse_lexicon(raw)
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
        logging.getLogger(__name__).error("Mimi lexicon disabled: %s", exc)
        return Lexicon(hashlib.sha256(raw).hexdigest(), {}, str(exc))


SUPPORTED_GLOSSARY_PROFILES: tuple[str, ...] = (GLOSSARY_PROFILE_V4,)

DEFAULT_LHS_NEWLINE_STRIP_FIELDS: tuple[str, ...] = (
    "unit_data.comment",
    "equipment_data.description",
    "unique_equipment_data.description",
    "ex_equipment_data.description",
)
DEFAULT_RHS_NEWLINE_STRIP_FIELDS: tuple[str, ...] = (
    "unit_data.comment",
    "room_unit_comments.description",
    "unit_comments.description",
)
DEFAULT_GLOBAL_EXCLUDE_FIELDS: tuple[str, ...] = (
    "unit_data.unit_name",
    "unit_profile.unit_name",
    "unit_background.unit_name",
    "event_navi_comment.character_name",
    "seven_navi_comment.character_name",
    "caravan_navi_comment.character_name",
    "caravan_buddy.name",
    "skill_data.description",
    "skill_action.description",
    "skill_action.level_up_disp",
    "event_story_detail.title",
    "actual_unit_background.unit_name_jp",
    "unlock_unit_condition.unit_name",
    "character_love_rankup_text.name",
    "gacha_pickup.name",
    "login_bonus_detail.character_name",
    "login_bonus_message_data.character_name",
    "navi_comment.character_name",
    "dear_chara.chara_name",
    "sre_announce_data.character_name",
    "mre_navi_comment.character_name",
    "empress_sfc_navi_comment.character_name",
    "sfc_navi_comment.character_name",
    "bsm_chara.name",
    "bsm_navi_comment.character_name",
    "kmk_navi_comment.character_name",
    "nbb_navi_comment.character_name",
    "obtent_navi_comment.character_name",
    "pkb_batter_condition.name",
    "pkb_navi_comment.character_name",
    "ttk_navi_comment.character_name",
    "srt_panel.detail_text",
)
# Fields whose embedded \n / \n\n breaks must never be stripped (PriconneBossDescFixup Rev 4 invariant).
BOSS_DESC_NEWLINE_PROTECTED_FIELDS: frozenset[str] = frozenset(
    {
        "unit_enemy_data.comment",
        "enemy_comment_override.comment",
        "skill_data.description",
    }
)
SKILL_ACTION_LITERAL_FIELDS: frozenset[tuple[str, str]] = frozenset(
    {
        ("skill_action", "description"),
        ("skill_action", "level_up_disp"),
    }
)
SUPPORTED_KYOUKA_SYNC_ON_ERROR: tuple[str, ...] = ("warn_and_continue", "fail")

_RHS_NEWLINE_RE = re.compile(r"[ \t]*\r?\n[ \t\r\n]*")
_LHS_NEWLINE_RE = re.compile(r"\r?\n")


def collapse_rhs_newlines(text: str) -> str:
    """Collapse embedded newlines (and adjacent spaces) in English RHS into single spaces."""
    if "\n" not in text and "\r" not in text:
        return text
    return _RHS_NEWLINE_RE.sub(" ", text).strip()


def strip_lhs_newlines(text: str) -> str:
    """Remove embedded newlines in Japanese LHS with no added space."""
    if "\n" not in text and "\r" not in text:
        return text
    return _LHS_NEWLINE_RE.sub("", text)


@dataclass(slots=True)
class NewlineStripConfig:
    enabled: bool = True
    lhs_fields: tuple[str, ...] = DEFAULT_LHS_NEWLINE_STRIP_FIELDS
    rhs_fields: tuple[str, ...] = DEFAULT_RHS_NEWLINE_STRIP_FIELDS

    def __post_init__(self) -> None:
        if not self.enabled:
            return
        bad_lhs = sorted(BOSS_DESC_NEWLINE_PROTECTED_FIELDS & set(self.lhs_fields))
        bad_rhs = sorted(BOSS_DESC_NEWLINE_PROTECTED_FIELDS & set(self.rhs_fields))
        if bad_lhs or bad_rhs:
            raise ValueError(
                "BossDescFixup newline-preservation invariant violated: "
                f"protected fields cannot be stripped (lhs={bad_lhs}, rhs={bad_rhs})"
            )

    def should_strip_lhs(self, source_table: str, field_path: str) -> bool:
        if not self.enabled or not self.lhs_fields or not source_table or not field_path:
            return False
        return f"{source_table}.{field_path}" in self.lhs_fields

    def should_strip_rhs(self, source_table: str, field_path: str) -> bool:
        if not self.enabled or not self.rhs_fields or not source_table or not field_path:
            return False
        return f"{source_table}.{field_path}" in self.rhs_fields


@dataclass(slots=True)
class GlobalMasterDbConfig:
    en_db_path: Path | None = None
    jp_ref_db_path: Path | None = None
    source_tag: str = ""
    exclude_fields: tuple[str, ...] = DEFAULT_GLOBAL_EXCLUDE_FIELDS
    propagate_shared_keys: bool = True
    skip_semantic_drift: bool = True
    auto_import_on_sync: bool = False
    exclude_entries: tuple[str, ...] = ()


@dataclass(slots=True)
class KyoukaSyncConfig:
    enabled: bool = False
    kyouka_root: Path | None = None
    python_executable: str = ""
    timeout_seconds: int = 180
    on_error: str = "warn_and_continue"


@dataclass(slots=True)
class SplitConfig:
    max_entries_per_batch: int = 80
    max_jp_chars_per_batch: int = 6000
    max_terms_per_batch: int = 60


@dataclass(slots=True)
class ValidationConfig:
    max_dialogue_line_chars: int = 65
    max_dialogue_lines: int = 3
    max_ui_label_chars: int = 80


@dataclass(slots=True)
class RunnerConfig:
    timeout_seconds: int = 120
    max_repair_rounds: int = 1
    agent_cli_cmd: str = ""


SUPPORTED_OPS_MODES: tuple[str, ...] = ("github", "zip", "agent", "hybrid")
SUPPORTED_HYBRID_LANES: tuple[str, ...] = ("agent", "zip", "github")


@dataclass(slots=True)
class AgentWaveConfig:
    workers_per_wave: int | None = None
    soft_ordinary_entries: int = 2000
    hard_ordinary_entries: int = 2400
    max_skill_groups: int = 300
    skill_only_max_groups: int = 320
    max_jp_chars: int | None = None
    max_packet_bytes: int | None = None


@dataclass(slots=True)
class WebSegmentConfig:
    soft_ordinary_entries: int = 250
    hard_ordinary_entries: int = 320
    max_skill_groups: int = 45
    max_jp_chars: int | None = 60_000
    max_packet_bytes: int | None = None
    max_packs: int = 40


@dataclass(slots=True)
class HybridConfig:
    lanes: tuple[str, ...] = ("agent", "zip", "github")
    batches_per_wave: int | None = None
    web_segment: WebSegmentConfig = field(default_factory=WebSegmentConfig)
    require_github_board: bool = False
    auto_open_dashboard: bool = True


@dataclass(slots=True)
class OpsConfig:
    github_preset: str = "standard"
    zip_preset: str = "bulk-zip"
    agent_preset: str = "standard"
    agent_jobs_dir: Path | None = None
    board_id: int | None = None
    credential_name: str = "Mimi.PrivateWorkerBoard"
    pilot_verified_modes: tuple[str, ...] = ()
    auto_batch_packs: dict[str, int] | None = None
    agent_wave: AgentWaveConfig = field(default_factory=AgentWaveConfig)
    hybrid: HybridConfig = field(default_factory=HybridConfig)


@dataclass(slots=True)
class GlossaryV4Config:
    cache_dir: Path = field(default_factory=lambda: repo_root() / "data" / "glossary_v4")
    pinned_revision: str = ""
    pinned_tree_sha256: str = ""


@dataclass(slots=True)
class MimiConfig:
    project_root: Path
    derived_db_path: Path
    ref_master_db_path: Path | None
    priconne_tl_root: Path
    workspace_db_path: Path
    archive_dir: Path
    workpack_dir: Path
    staging_dir: Path
    reports_dir: Path
    extraction_schema_path: Path
    pattern_rules_path: Path = field(default_factory=lambda: repo_root() / "config" / "pattern_rules.json")
    glossary_dir: Path | None = None
    glossary_profile: str = GLOSSARY_PROFILE_V4
    glossary_v4: GlossaryV4Config = field(default_factory=GlossaryV4Config)
    include_skill_action_literals: bool = False
    newline_strip: NewlineStripConfig = field(default_factory=NewlineStripConfig)
    global_masterdb: GlobalMasterDbConfig = field(default_factory=GlobalMasterDbConfig)
    kyouka_sync: KyoukaSyncConfig = field(default_factory=KyoukaSyncConfig)
    split: SplitConfig = field(default_factory=SplitConfig)
    validation: ValidationConfig = field(default_factory=ValidationConfig)
    runner: RunnerConfig = field(default_factory=RunnerConfig)
    ops: OpsConfig = field(default_factory=OpsConfig)

    @property
    def tl_text_dir(self) -> Path:
        return self.priconne_tl_root / "src" / "BepInEx" / "Translation" / "en" / "Text"

    @property
    def tl_config_ini(self) -> Path:
        return self.priconne_tl_root / "src" / "BepInEx" / "config" / "AutoTranslatorConfig.ini"

    @property
    def resolved_glossary_dir(self) -> Path:
        if self.glossary_dir is not None:
            return self.glossary_dir
        return self.priconne_tl_root / "docs" / "glossary"

    @property
    def resolved_glossary_path(self) -> Path:
        return self.resolved_glossary_dir


def _resolve_path(root: Path, raw: str | None) -> Path | None:
    if not raw:
        return None
    p = Path(raw)
    if p.is_absolute():
        return p
    return (root / p).resolve()


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(
    *,
    config_path: Path | None = None,
    project_root: Path | None = None,
    overrides: dict[str, Any] | None = None,
) -> MimiConfig:
    """Load merged configuration: default_config.json -> local_config.json -> env -> overrides."""
    root = (project_root or repo_root()).resolve()
    default_file = root / "config" / "default_config.json"
    data: dict[str, Any] = {}
    if default_file.is_file():
        data = json.loads(default_file.read_text(encoding="utf-8"))

    local_file = root / "local_config.json"
    if local_file.is_file():
        data = _deep_merge(data, json.loads(local_file.read_text(encoding="utf-8")))

    if config_path is not None:
        if not config_path.is_file():
            raise FileNotFoundError(
                f"Explicit --config file not found or not a regular file: {config_path}"
            )
        data = _deep_merge(data, json.loads(config_path.read_text(encoding="utf-8")))

    env_map = {
        "MIMI_DERIVED_DB": ("derived_db_path",),
        "MIMI_REF_MASTER_DB": ("ref_master_db_path",),
        "MIMI_TL_ROOT": ("priconne_tl_root",),
        "MIMI_GLOSSARY_DIR": ("glossary_dir",),
        "MIMI_GLOSSARY_PROFILE": ("glossary_profile",),
        "MIMI_WORKSPACE_DB": ("workspace_db_path",),
        "MIMI_ARCHIVE_DIR": ("archive_dir",),
        "MIMI_WORKPACK_DIR": ("workpack_dir",),
        "MIMI_STAGING_DIR": ("staging_dir",),
        "MIMI_REPORTS_DIR": ("reports_dir",),
        "MIMI_GLOBAL_EN_DB": ("global_masterdb", "en_db_path"),
        "MIMI_GLOBAL_JP_REF_DB": ("global_masterdb", "jp_ref_db_path"),
        "MIMI_GLOBAL_SOURCE_TAG": ("global_masterdb", "source_tag"),
        "MIMI_KYOUKA_ROOT": ("kyouka_sync", "kyouka_root"),
        "MIMI_KYOUKA_PYTHON": ("kyouka_sync", "python_executable"),
        "MIMI_AGENT_JOBS_DIR": ("ops", "agent_jobs_dir"),
        "MIMI_AGENT_CLI_CMD": ("runner", "agent_cli_cmd"),
    }
    for env_key, path_keys in env_map.items():
        val = os.environ.get(env_key)
        if val:
            if len(path_keys) == 1:
                data[path_keys[0]] = val
            else:
                section = data.setdefault(path_keys[0], {})
                section[path_keys[1]] = val

    if overrides:
        clean_overrides = {k: v for k, v in overrides.items() if v is not None}
        data = _deep_merge(data, clean_overrides)

    split_raw = data.get("split", {})
    val_raw = data.get("validation", {})
    run_raw = data.get("runner", {})

    def _require_int_setting(raw: Any, name: str, *, minimum: int = 1) -> int:
        if type(raw) is bool or not isinstance(raw, int) or raw < minimum:
            raise ValueError(f"{name} must be an integer >= {minimum}")
        return int(raw)

    def _require_optional_int_setting(raw: Any, name: str, *, minimum: int = 1) -> int | None:
        if raw is None:
            return None
        return _require_int_setting(raw, name, minimum=minimum)

    def _require_bool_setting(raw: Any, name: str) -> bool:
        if type(raw) is not bool:
            raise ValueError(f"{name} must be a boolean")
        return raw

    ops_raw = data.get("ops", {})
    verified = ops_raw.get("pilot_verified_modes", [])
    if type(verified) is not list or any(mode not in SUPPORTED_OPS_MODES for mode in verified):
        raise ValueError("ops.pilot_verified_modes must list github, zip, agent or hybrid")
    raw_agent_jobs_dir = ops_raw.get("agent_jobs_dir")
    if raw_agent_jobs_dir is not None and not isinstance(raw_agent_jobs_dir, str):
        raise ValueError("ops.agent_jobs_dir must be a string path or null")
    raw_auto_batch = ops_raw.get("auto_batch_packs")
    auto_batch: dict[str, int] | None = None
    if raw_auto_batch is not None:
        if type(raw_auto_batch) is not dict or any(
            k not in SUPPORTED_OPS_MODES or type(v) is bool or type(v) is not int or v < 1
            for k, v in raw_auto_batch.items()
        ):
            raise ValueError("ops.auto_batch_packs must map github/zip/agent/hybrid to positive integers")
        auto_batch = {str(k): int(v) for k, v in raw_auto_batch.items()}

    wave_raw = ops_raw.get("agent_wave")
    if wave_raw is None:
        agent_wave = AgentWaveConfig()
    else:
        if type(wave_raw) is not dict:
            raise ValueError("ops.agent_wave must be a JSON object")
        agent_wave = AgentWaveConfig(
            workers_per_wave=_require_optional_int_setting(
                wave_raw.get("workers_per_wave", None), "ops.agent_wave.workers_per_wave",
            ),
            soft_ordinary_entries=_require_int_setting(
                wave_raw.get("soft_ordinary_entries", 2000), "ops.agent_wave.soft_ordinary_entries",
            ),
            hard_ordinary_entries=_require_int_setting(
                wave_raw.get("hard_ordinary_entries", 2400), "ops.agent_wave.hard_ordinary_entries",
            ),
            max_skill_groups=_require_int_setting(
                wave_raw.get("max_skill_groups", 300), "ops.agent_wave.max_skill_groups",
            ),
            skill_only_max_groups=_require_int_setting(
                wave_raw.get("skill_only_max_groups", 320), "ops.agent_wave.skill_only_max_groups",
            ),
            max_jp_chars=_require_optional_int_setting(
                wave_raw.get("max_jp_chars", None), "ops.agent_wave.max_jp_chars",
            ),
            max_packet_bytes=_require_optional_int_setting(
                wave_raw.get("max_packet_bytes", None), "ops.agent_wave.max_packet_bytes",
            ),
        )
        if agent_wave.hard_ordinary_entries < agent_wave.soft_ordinary_entries:
            raise ValueError(
                "ops.agent_wave.hard_ordinary_entries must be >= ops.agent_wave.soft_ordinary_entries"
            )

    hybrid_raw = ops_raw.get("hybrid")
    if hybrid_raw is None:
        hybrid_cfg = HybridConfig()
    else:
        if type(hybrid_raw) is not dict:
            raise ValueError("ops.hybrid must be a JSON object")
        raw_lanes = hybrid_raw.get("lanes", list(SUPPORTED_HYBRID_LANES))
        if (
            type(raw_lanes) is not list
            or not raw_lanes
            or any(type(item) is not str or item not in SUPPORTED_HYBRID_LANES for item in raw_lanes)
        ):
            raise ValueError("ops.hybrid.lanes must be a non-empty list of agent/zip/github")
        dedup_lanes = tuple(dict.fromkeys(raw_lanes))
        ws_raw = hybrid_raw.get("web_segment")
        if ws_raw is None:
            web_seg = WebSegmentConfig()
        else:
            if type(ws_raw) is not dict:
                raise ValueError("ops.hybrid.web_segment must be a JSON object")
            web_seg = WebSegmentConfig(
                soft_ordinary_entries=_require_int_setting(
                    ws_raw.get("soft_ordinary_entries", 250), "ops.hybrid.web_segment.soft_ordinary_entries",
                ),
                hard_ordinary_entries=_require_int_setting(
                    ws_raw.get("hard_ordinary_entries", 320), "ops.hybrid.web_segment.hard_ordinary_entries",
                ),
                max_skill_groups=_require_int_setting(
                    ws_raw.get("max_skill_groups", 45), "ops.hybrid.web_segment.max_skill_groups",
                ),
                max_jp_chars=_require_optional_int_setting(
                    ws_raw.get("max_jp_chars", 60_000), "ops.hybrid.web_segment.max_jp_chars",
                ),
                max_packet_bytes=_require_optional_int_setting(
                    ws_raw.get("max_packet_bytes", None), "ops.hybrid.web_segment.max_packet_bytes",
                ),
                max_packs=_require_int_setting(
                    ws_raw.get("max_packs", 40), "ops.hybrid.web_segment.max_packs",
                ),
            )
            if web_seg.hard_ordinary_entries < web_seg.soft_ordinary_entries:
                raise ValueError(
                    "ops.hybrid.web_segment.hard_ordinary_entries must be >= soft_ordinary_entries"
                )
            if web_seg.max_packs > 495:
                raise ValueError("ops.hybrid.web_segment.max_packs must be <= 495 (ZIP member limit)")
        hybrid_cfg = HybridConfig(
            lanes=dedup_lanes,
            batches_per_wave=_require_optional_int_setting(
                hybrid_raw.get("batches_per_wave", None), "ops.hybrid.batches_per_wave",
            ),
            web_segment=web_seg,
            require_github_board=_require_bool_setting(
                hybrid_raw.get("require_github_board", False), "ops.hybrid.require_github_board",
            ),
            auto_open_dashboard=_require_bool_setting(
                hybrid_raw.get("auto_open_dashboard", True), "ops.hybrid.auto_open_dashboard",
            ),
        )

    ops_kwargs = {k: v for k, v in ops_raw.items() if k not in ("agent_wave", "hybrid")}
    ops = OpsConfig(
        **{
            **ops_kwargs,
            "agent_jobs_dir": _resolve_path(root, raw_agent_jobs_dir.strip() if raw_agent_jobs_dir else None),
            "pilot_verified_modes": tuple(verified),
            "auto_batch_packs": auto_batch,
            "agent_wave": agent_wave,
            "hybrid": hybrid_cfg,
        }
    )
    if any(preset not in ("precision", "standard", "bulk-zip")
           for preset in (ops.github_preset, ops.zip_preset, ops.agent_preset)):
        raise ValueError("Invalid ops default capacity preset")
    if ops.board_id is not None and (type(ops.board_id) is not int or ops.board_id < 1):
        raise ValueError("ops.board_id must be a positive integer")
    raw_glossary_profile = (
        data["glossary_profile"]
        if "glossary_profile" in data
        else GLOSSARY_PROFILE_V4
    )
    gv4_raw = data.get("glossary_v4")
    if gv4_raw is None:
        glossary_v4 = GlossaryV4Config(cache_dir=(root / "data" / "glossary_v4").resolve())
    else:
        if type(gv4_raw) is not dict:
            raise ValueError("glossary_v4 must be a JSON object")
        glossary_v4 = GlossaryV4Config(
            cache_dir=_resolve_path(root, gv4_raw.get("cache_dir", "data/glossary_v4"))
            or (root / "data" / "glossary_v4"),
            pinned_revision=str(gv4_raw.get("pinned_revision", "") or "").strip(),
            pinned_tree_sha256=str(gv4_raw.get("pinned_tree_sha256", "") or "").strip().lower(),
        )
    raw_inc_sa_literals = data.get("include_skill_action_literals", False)
    if type(raw_inc_sa_literals) is not bool:
        raise ValueError("include_skill_action_literals must be a boolean")

    nl_raw = data.get("newline_strip")
    if nl_raw is None:
        newline_strip = NewlineStripConfig()
    else:
        if type(nl_raw) is not dict:
            raise ValueError("newline_strip must be a JSON object")
        nl_enabled = nl_raw.get("enabled", True)
        if type(nl_enabled) is not bool:
            raise ValueError("newline_strip.enabled must be a boolean")
        raw_lhs = nl_raw.get("lhs_fields", list(DEFAULT_LHS_NEWLINE_STRIP_FIELDS))
        raw_rhs = nl_raw.get("rhs_fields", list(DEFAULT_RHS_NEWLINE_STRIP_FIELDS))
        for field_key, raw_list in (("lhs_fields", raw_lhs), ("rhs_fields", raw_rhs)):
            if type(raw_list) is not list or any(
                type(item) is not str or "." not in item.strip() or not all(item.strip().split(".", 1))
                for item in raw_list
            ):
                raise ValueError(
                    f"newline_strip.{field_key} must be a list of 'table.field' strings"
                )
        newline_strip = NewlineStripConfig(
            enabled=nl_enabled,
            lhs_fields=tuple(item.strip() for item in raw_lhs),
            rhs_fields=tuple(item.strip() for item in raw_rhs),
        )

    gm_raw = data.get("global_masterdb")
    if gm_raw is None:
        global_masterdb = GlobalMasterDbConfig()
    else:
        if type(gm_raw) is not dict:
            raise ValueError("global_masterdb must be a JSON object")
        gm_en_raw = gm_raw.get("en_db_path")
        gm_jp_raw = gm_raw.get("jp_ref_db_path")
        if gm_en_raw is not None and not isinstance(gm_en_raw, str):
            raise ValueError("global_masterdb.en_db_path must be a string path or null")
        if gm_jp_raw is not None and not isinstance(gm_jp_raw, str):
            raise ValueError("global_masterdb.jp_ref_db_path must be a string path or null")
        gm_tag = gm_raw.get("source_tag", "")
        if not isinstance(gm_tag, str):
            raise ValueError("global_masterdb.source_tag must be a string")
        raw_gm_excl = gm_raw.get("exclude_fields", list(DEFAULT_GLOBAL_EXCLUDE_FIELDS))
        if type(raw_gm_excl) is not list or any(
            type(item) is not str or "." not in item.strip() or not all(item.strip().split(".", 1))
            for item in raw_gm_excl
        ):
            raise ValueError("global_masterdb.exclude_fields must be a list of 'table.field' strings")
        raw_entries = gm_raw.get("exclude_entries", [])
        if type(raw_entries) is not list or any(
            type(spec) is not str or not re.fullmatch(r"\w+\.\w+:\S[^\r\n]*", spec.strip())
            for spec in raw_entries
        ):
            raise ValueError("global_masterdb.exclude_entries must be a list of 'table.field:record_key' strings")
        gm_prop = gm_raw.get("propagate_shared_keys", True)
        gm_skip_drift = gm_raw.get("skip_semantic_drift", True)
        gm_auto = gm_raw.get("auto_import_on_sync", False)
        for flag_name, flag_val in (
            ("propagate_shared_keys", gm_prop),
            ("skip_semantic_drift", gm_skip_drift),
            ("auto_import_on_sync", gm_auto),
        ):
            if type(flag_val) is not bool:
                raise ValueError(f"global_masterdb.{flag_name} must be a boolean")
        global_masterdb = GlobalMasterDbConfig(
            en_db_path=_resolve_path(root, gm_en_raw.strip() if gm_en_raw else None),
            jp_ref_db_path=_resolve_path(root, gm_jp_raw.strip() if gm_jp_raw else None),
            source_tag=gm_tag.strip(),
            exclude_fields=tuple(item.strip() for item in raw_gm_excl),
            exclude_entries=tuple(spec.strip() for spec in raw_entries),
            propagate_shared_keys=gm_prop,
            skip_semantic_drift=gm_skip_drift,
            auto_import_on_sync=gm_auto,
        )

    ks_raw = data.get("kyouka_sync")
    if ks_raw is None:
        kyouka_sync = KyoukaSyncConfig()
    else:
        if type(ks_raw) is not dict:
            raise ValueError("kyouka_sync must be a JSON object")
        ks_enabled = _require_bool_setting(ks_raw.get("enabled", False), "kyouka_sync.enabled")
        ks_root_raw = ks_raw.get("kyouka_root")
        if ks_root_raw is not None and not isinstance(ks_root_raw, str):
            raise ValueError("kyouka_sync.kyouka_root must be a string path or null")
        ks_py_raw = ks_raw.get("python_executable", "")
        if ks_py_raw is None:
            ks_py = ""
        elif isinstance(ks_py_raw, str):
            ks_py = ks_py_raw.strip()
            if "\x00" in ks_py or "\n" in ks_py or "\r" in ks_py:
                raise ValueError("kyouka_sync.python_executable contains invalid control characters")
        else:
            raise ValueError("kyouka_sync.python_executable must be a string or null")
        ks_timeout = _require_int_setting(
            ks_raw.get("timeout_seconds", 180), "kyouka_sync.timeout_seconds", minimum=5,
        )
        if ks_timeout > 1800:
            raise ValueError("kyouka_sync.timeout_seconds must be <= 1800")
        ks_on_error = ks_raw.get("on_error", "warn_and_continue")
        if type(ks_on_error) is not str or ks_on_error not in SUPPORTED_KYOUKA_SYNC_ON_ERROR:
            raise ValueError(
                f"kyouka_sync.on_error must be one of {SUPPORTED_KYOUKA_SYNC_ON_ERROR!r}"
            )
        kyouka_sync = KyoukaSyncConfig(
            enabled=ks_enabled,
            kyouka_root=_resolve_path(root, ks_root_raw.strip() if ks_root_raw else None),
            python_executable=ks_py,
            timeout_seconds=ks_timeout,
            on_error=ks_on_error,
        )

    return MimiConfig(
        project_root=root,
        derived_db_path=_resolve_path(root, data.get("derived_db_path", "master_cdb_derived.db"))
        or (root / "master_cdb_derived.db"),
        ref_master_db_path=_resolve_path(root, data.get("ref_master_db_path")),
        priconne_tl_root=_resolve_path(root, data.get("priconne_tl_root", "PriconneRe-TL"))
        or (root / "PriconneRe-TL"),
        workspace_db_path=_resolve_path(root, data.get("workspace_db_path", "data/mimi.db"))
        or (root / "data" / "mimi.db"),
        archive_dir=_resolve_path(root, data.get("archive_dir", "data/archive"))
        or (root / "data" / "archive"),
        workpack_dir=_resolve_path(root, data.get("workpack_dir", "workspace"))
        or (root / "workspace"),
        staging_dir=_resolve_path(root, data.get("staging_dir", "out/xuat"))
        or (root / "out" / "xuat"),
        reports_dir=_resolve_path(root, data.get("reports_dir", "reports"))
        or (root / "reports"),
        extraction_schema_path=_resolve_path(
            root, data.get("extraction_schema_path", "config/extraction_schema.json")
        )
        or (root / "config" / "extraction_schema.json"),
        pattern_rules_path=_resolve_path(
            root, data.get("pattern_rules_path", "config/pattern_rules.json")
        )
        or (root / "config" / "pattern_rules.json"),
        glossary_dir=_resolve_path(root, data.get("glossary_dir")),
        glossary_profile=raw_glossary_profile,
        glossary_v4=glossary_v4,
        include_skill_action_literals=raw_inc_sa_literals,
        newline_strip=newline_strip,
        global_masterdb=global_masterdb,
        kyouka_sync=kyouka_sync,
        split=SplitConfig(
            max_entries_per_batch=_require_int_setting(
                split_raw.get("max_entries_per_batch", 80), "split.max_entries_per_batch",
            ),
            max_jp_chars_per_batch=_require_int_setting(
                split_raw.get("max_jp_chars_per_batch", 6000), "split.max_jp_chars_per_batch",
            ),
            max_terms_per_batch=_require_int_setting(
                split_raw.get("max_terms_per_batch", 60), "split.max_terms_per_batch",
            ),
        ),
        validation=ValidationConfig(
            max_dialogue_line_chars=_require_int_setting(
                val_raw.get("max_dialogue_line_chars", 65), "validation.max_dialogue_line_chars",
            ),
            max_dialogue_lines=_require_int_setting(
                val_raw.get("max_dialogue_lines", 3), "validation.max_dialogue_lines",
            ),
            max_ui_label_chars=_require_int_setting(
                val_raw.get("max_ui_label_chars", 80), "validation.max_ui_label_chars",
            ),
        ),
        ops=ops,
        runner=RunnerConfig(
            timeout_seconds=_require_int_setting(
                run_raw.get("timeout_seconds", 120), "runner.timeout_seconds",
            ),
            max_repair_rounds=_require_int_setting(
                run_raw.get("max_repair_rounds", 1), "runner.max_repair_rounds", minimum=0,
            ),
            agent_cli_cmd=str(run_raw.get("agent_cli_cmd", "")),
        ),
    )
