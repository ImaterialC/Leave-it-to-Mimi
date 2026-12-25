"""Focused regression checks for PR 7A nested hybrid dispatch."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from mimi.config import load_config
from mimi.ops import capacity, protocol, reset


def _pack(index: int, *, entries: int = 100) -> dict[str, object]:
    return {
        "workpack_id": f"unit_100001_p{index:03}_test",
        "entry_ids": [f"e{index}-{n}" for n in range(entries)],
        "jp_chars": entries * 4,
        "bytes": entries * 20,
        "unit_id": 100001,
    }


def test_hybrid_config_defaults_and_strict_bounds(tmp_path: Path) -> None:
    cfg = load_config(project_root=tmp_path)
    assert cfg.ops.agent_wave.hard_ordinary_entries >= cfg.ops.agent_wave.soft_ordinary_entries
    assert cfg.ops.hybrid.lanes == ("agent", "zip", "github")
    assert cfg.ops.hybrid.web_segment.max_packs == 40

    with pytest.raises(ValueError, match="hard_ordinary_entries"):
        load_config(project_root=tmp_path, overrides={"ops": {"agent_wave": {
            "soft_ordinary_entries": 5, "hard_ordinary_entries": 4,
        }}})
    with pytest.raises(ValueError, match="max_packs"):
        load_config(project_root=tmp_path, overrides={"ops": {"hybrid": {
            "web_segment": {"max_packs": 496},
        }}})
    with pytest.raises(ValueError, match="lanes"):
        load_config(project_root=tmp_path, overrides={"ops": {"hybrid": {"lanes": ["local"]}}})


def test_nested_partition_conserves_each_parent_batch() -> None:
    cfg = load_config()
    packs = [_pack(i, entries=80) for i in range(1, 9)]
    batches = capacity.partition_nested_hybrid(packs, agent_cfg=cfg.ops.agent_wave,
                                               hybrid_cfg=cfg.ops.hybrid, max_batches=2)
    assert batches
    for batch in batches:
        segment_packs = [pack for segment in batch["segments"] for pack in segment["packs"]]
        assert {p["workpack_id"] for p in segment_packs} == {
            p["workpack_id"] for p in batch["packs"]
        }
        assert len(segment_packs) == len(batch["packs"])


def test_protocol_limits_lock_retry_and_stdlib_boundary(tmp_path: Path) -> None:
    assert protocol.WINDOW_MAX_WIRE_BYTES == 7500
    assert not any(line.lstrip().startswith(("import mimi", "from mimi"))
                   for line in Path(protocol.__file__).read_text(encoding="utf-8").splitlines())

    lock_path = tmp_path / ".worker.lock"
    acquired = threading.Event()
    with protocol.lock(lock_path):
        def contender() -> None:
            try:
                with protocol.lock(lock_path, wait_seconds=2):
                    acquired.set()
            except OSError as exc:
                errors.append(exc)

        errors: list[OSError] = []
        thread = threading.Thread(target=contender)
        thread.start()
        time.sleep(0.2)
    thread.join(timeout=3)
    assert not errors
    assert acquired.is_set()


def test_jobs_reset_recognizes_batch_and_segment_directories(tmp_path: Path) -> None:
    cfg = load_config(project_root=tmp_path, overrides={"ops": {"agent_jobs_dir": str(tmp_path / "jobs")}})
    root = cfg.ops.agent_jobs_dir
    assert root is not None
    run = root / "dispatch" / "run_123"
    (run / "b01").mkdir(parents=True)
    (run / "w01").mkdir()
    found = reset._WORKER_DIR_RE
    assert found.fullmatch("b01")
    assert found.fullmatch("w01")