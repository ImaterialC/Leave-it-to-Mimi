"""Independent, immutable ConstText observations. Never participate in MasterDB removal."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from mimi.workpack.binding import parse_json_unique_object

BUNDLE = "consttext_consttext.unity3d"
KEY = "a/" + BUNDLE
OUTPUT = "0_MasterDB/ConstText.txt"
JP = re.compile(r"[ぁ-ヿ㐀-鿿々]")
SLOT = re.compile(r"\{([0-9]{1,2})(?::(D[1-9]|0{1,8}))?\}")
CHAPTER = 1705075304
PILOT = {
    1: ("人馬弓カウス・メディア", "人馬衣アルカブ", "人馬環アルナスル"),
    2: ("白羊杖ハマル", "白羊蔽リリーボレア", "白羊飾ボタイン"),
}
PAIRS = {1: (4106502, 4201502, 4302530), 2: (4109502, 4203502, 4305530)}
EXCHANGE = {"自動交換結果": [1304320522, 1781738168], "未交換のイベント報酬券を交換しました。": [1216074760]}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(value):
    return sha(canonical(value).encode())


def bounded(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"Size limit exceeded: {path.name}")
    return data


def validate(raw):
    data = parse_json_unique_object(raw.decode("utf-8-sig"), context="ConstText")
    expected = dict(schema_version=1, source_type="Elements.ConstTextScriptableObject",
                    name="ConstText", source_bundle=BUNDLE, truncated=False, truncation_reasons=[],
                    invalid_row_count=0, missing_field_row_count=0, duplicate_text_id_count=0,
                    oversized_text_count=0)
    if not isinstance(data, dict) or any(type(data.get(k)) is not type(v) or data[k] != v
                                         for k, v in expected.items()):
        raise ValueError("Invalid or incomplete ConstText header")
    rows = data.get("records")
    if (not isinstance(rows, list) or not 0 < len(rows) <= 100000
            or type(data.get("record_count")) is not int or data["record_count"] != len(rows)
            or type(data.get("japanese_record_count")) is not int
            or not 0 <= data["japanese_record_count"] <= len(rows)):
        raise ValueError("Invalid ConstText counts")
    result = {}
    for i, row in enumerate(rows):
        if (not isinstance(row, dict) or type(row.get("index")) is not int or row["index"] != i
                or type(row.get("text_id")) is not int or row["text_id"] in result
                or not isinstance(row.get("text"), str) or len(row["text"]) > 65536
                or "\x00" in row["text"]):
            raise ValueError(f"Invalid ConstText row {i}")
        row["text"].encode("utf-8")
        result[row["text_id"]] = row["text"]
    return result


# Isolate UnityPy and Kyouka imports from Mimi. Only a configured installation is trusted.
_EXTRACT = """
import sys, json, pathlib
sys.path.insert(0, sys.argv[1])
import UnityPy
from src.monobehaviour_extractors import _build_consttext_payload
UnityPy.config.FALLBACK_UNITY_VERSION = "6000.0.58f2"
env = UnityPy.load(sys.stdin.buffer.read())
trees = [o.read_typetree() for o in env.objects if o.type.name == 'MonoBehaviour']
tree, = [t for t in trees if t.get('m_Name') == 'ConstText' and 'dataArray' in t]
_, payload = _build_consttext_payload(tree=tree, data={}, bundle_name=sys.argv[2], path_id=0, on_log=None)
sys.stdout.buffer.write(json.dumps(payload, ensure_ascii=True, sort_keys=True).encode())
"""


def _current(cfg):
    default = Path(os.environ.get("LOCALAPPDATA", "." )).parent / "LocalLow/Cygames/PrincessConnectReDive"
    root = Path(os.getenv("MIMI_GAME_ROOT", str(default))).resolve(strict=True)
    db = root / "manifest.db"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        token, = conn.execute("SELECT v FROM t WHERE k=?", (KEY,)).fetchone() or (None,)
    if isinstance(token, bytes):
        token = token.decode("ascii")
    if not token or not re.fullmatch("[a-fA-F0-9]{16}", str(token)):
        raise ValueError("No current asset token")
    name = hashlib.sha1(BUNDLE.encode()).hexdigest()
    asset = bounded(root / "a" / name, 16 << 20)
    pattern = re.compile(rb"(?m)^" + re.escape(KEY.encode()) + b"," + str(token).encode()
                         + rb",[^,\r\n]*," + str(len(asset)).encode() + rb",")
    manifests = []
    for path in sorted((root / "manifest").iterdir()):
        if path.is_file() and path.stat().st_size <= 32 << 20:
            raw = bounded(path, 32 << 20)
            if pattern.search(raw):
                manifests.append(sha(raw))
    if not manifests:
        raise ValueError("Manifest token or bundle size mismatch")
    kyouka = cfg.kyouka_sync.kyouka_root
    if not kyouka:
        raise ValueError("Configure MIMI_KYOUKA_ROOT for bundle extraction")
    extractor = sha((kyouka / "src/monobehaviour_extractors.py").read_bytes())
    proc = subprocess.run([cfg.kyouka_sync.python_executable or sys.executable, "-I", "-B", "-c",
                           _EXTRACT, str(kyouka), BUNDLE], input=asset, capture_output=True,
                          check=True, timeout=90)
    if len(proc.stdout) > 32 << 20:
        raise ValueError("Oversized ConstText payload")
    rows = validate(proc.stdout)
    return rows, dict(status="current", manifest=manifests, token=token, bundle=sha(asset),
                      extractor=extractor, payload=sha(proc.stdout)), proc.stdout


def snapshot(cfg):
    try:
        rows, receipt, raw = _current(cfg)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        rows, raw = {}, b""
        receipt = dict(status="unavailable", error=str(exc)[:240])
    local = os.getenv("MIMI_CONSTTEXT_JSON")
    if local:
        try:
            supplied = bounded(Path(local), 32 << 20)
            other = validate(supplied)
            receipt.update(local_sha=sha(supplied), local_count=len(other),
                           local_matches=bool(rows) and rows == other)
            if not rows:
                rows, raw = other, supplied
                receipt["status"] = "inspection_only"
        except (OSError, ValueError) as exc:
            receipt["local_error"] = str(exc)
    return rows, receipt, raw


def classify(text):
    if not text.strip():
        return "blank"
    if not JP.search(text):
        return "non_jp"
    if re.search(r"[{}]", SLOT.sub("", text)) or re.search(r"%[-0-9.]*[sdf]", text):
        return "unsupported"
    if SLOT.search(text):
        return "template"
    return "fragment" if text != text.strip() or len(text) == 1 else "literal"


def observe(template, display):
    """Only accept bounded decimal arguments. Repeated slots must agree numerically."""
    slots = list(SLOT.finditer(template))
    if not slots or len(slots) > 8 or len(display) > 1024 or len(template) > 512:
        return None
    parts, end = [], 0
    for idx, slot in enumerate(slots):
        sep = template[end:slot.start()]
        if idx and (not sep or sep[0].isdecimal()):
            return None
        parts.extend((re.escape(sep), r"([0-9]{1,10})"))
        end = slot.end()
    match = re.fullmatch("".join(parts) + re.escape(template[end:]), display)
    if not match:
        return None
    args = {}
    for slot, value in zip(slots, match.groups(), strict=True):
        key, fmt = slot.groups()
        width = int(fmt[1:]) if fmt and fmt.startswith("D") else len(fmt or "")
        number = int(value)
        if str(number).zfill(width) != value or args.setdefault(key, number) != number:
            return None
    return args


def local_observations():
    """One exact displayed JP string per JSONL line. No replacement values or patterns."""
    path = os.getenv("MIMI_DYNAMIC_OBSERVATIONS")
    if not path:
        return set(), None
    raw = bounded(Path(path), 4 << 20)
    seen = set()
    for number, line in enumerate(raw.decode("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        value = json.loads(line)
        if (not isinstance(value, str) or not JP.search(value) or len(value) > 1024
                or "\0" in value or number > 10000):
            raise ValueError(f"Invalid dynamic observation at line {number}")
        seen.add(value)
    return seen, sha(raw)


def compositions(rows, equipment, observations):
    """No Cartesian expansion. Extra hypotheses require an actual displayed string."""
    template = rows.get(CHAPTER)
    pilot = {f"【{ch}章】{base}{suffix}" for ch, bases in PILOT.items()
             for base in bases for suffix in ("", "《R》")}
    for key in sorted(pilot | {s for s in observations if re.match(r"^【[0-9]{1,10}章】.", s)}):
        prefix, base = key.split("】", 1)
        args = observe(template, prefix + "】") if template == "【{0}章】" else None
        expected = []
        if key in pilot:
            chapter = int(prefix[1])
            first = PAIRS[chapter][PILOT[chapter].index(base.removesuffix("《R》"))]
            expected = [f"ex_equipment_id={first}", f"ex_equipment_id={first + 1}"]
        yield key, dict(template_id=CHAPTER, template=template, args=args, base=base, expected=expected,
                        members=equipment.get(base, []), pilot=key in pilot,
                        observed=key in observations or key in pilot)
    # Prefix-indexed matching of other numeric runtime templates, including suffix forms.
    import bisect
    keys = sorted(s for s in observations if len(s) <= 1024 and re.search("[0-9]", s))
    for tid, text in rows.items():
        if tid == CHAPTER or classify(text) != "template":
            continue
        prefix = text[:SLOT.search(text).start()]
        for i in range(bisect.bisect_left(keys, prefix), len(keys)):
            if not keys[i].startswith(prefix):
                break
            args = observe(text, keys[i])
            if args is not None:
                yield keys[i], dict(template_id=tid, template=text, args=args, observed=True)
