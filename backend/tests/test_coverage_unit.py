"""覆盖度分析纯逻辑测试：测量段、缺口、截止过滤、闸门优先级。"""

from datetime import datetime, timedelta, timezone

import pytest

from src.business.retest import (
    MANUAL_ACTION,
    apply_coverage_gate,
    build_next_shift_list,
    chip_band,
    coverage_snapshot,
    select_samples,
)


def test_chip_band_boundaries():
    assert chip_band(0.0)["code"] == "chip_low"
    assert chip_band(19.99)["code"] == "chip_low"
    assert chip_band(20.0)["code"] == "chip_mid"
    assert chip_band(34.99)["code"] == "chip_mid"
    assert chip_band(35.0)["code"] == "chip_high"
    assert chip_band(150.0)["code"] == "chip_high"
    with pytest.raises(ValueError):
        chip_band(151)


def _candidate(case_id, material, chip):
    return {"case_id": case_id, "cohort": "candidate", "shift_lot": "NEXT",
            "material": material, "chip_um": chip}


def test_mid_concentrated_samples_miss_high_band_for_high_chip_candidate():
    candidates = [_candidate("C-HIGH", "椴木余板", 42.0)]
    samples = [
        {"id": "s1", "material": "椴木余板", "chip_um": 27.0},
        {"id": "s2", "material": "椴木余板", "chip_um": 31.0},
        {"id": "s3", "material": "椴木余板", "chip_um": 22.0},
    ]
    snap = coverage_snapshot(candidates, samples)
    report = snap["by_material"]["椴木余板"]
    assert report["bands"]["chip_mid"]["count"] == 3
    assert report["bands"]["chip_high"]["count"] == 0
    assert report["missing_bands"] == ["chip_high"]
    assert report["status"] == "insufficient"
    gap = snap["material_gaps"][0]
    assert gap["band_code"] == "chip_high"
    assert "高崩边段" in gap["band_label"]
    assert snap["retest_samples_considered"] == 3
    assert "不能当作材料或模型的全体准确率" in snap["notice"]


def test_present_matching_band_is_sufficient():
    candidates = [_candidate("C-HIGH", "椴木余板", 40.0)]
    samples = [{"id": "s1", "material": "椴木余板", "chip_um": 38.0}]
    snap = coverage_snapshot(candidates, samples)
    assert snap["by_material"]["椴木余板"]["status"] == "sufficient"
    assert snap["material_gaps"] == []


def test_cutoff_excludes_late_samples_only_in_later_snapshot():
    t0 = datetime(2026, 12, 8, 8, 0, tzinfo=timezone.utc)
    samples = [
        {"id": "early", "material": "M", "chip_um": 25.0,
         "received_at": t0 + timedelta(minutes=10)},
        {"id": "late", "material": "M", "chip_um": 40.0,
         "received_at": t0 + timedelta(hours=2)},
    ]
    candidates = [_candidate("C1", "M", 40.0)]
    at_board_cutoff = coverage_snapshot(candidates, samples, cutoff_at=t0 + timedelta(minutes=30))
    assert at_board_cutoff["considered_sample_ids"] == ["early"]
    assert at_board_cutoff["retest_samples_excluded_late"] == 1
    assert at_board_cutoff["by_material"]["M"]["missing_bands"] == ["chip_high"]

    later = coverage_snapshot(candidates, samples, cutoff_at=t0 + timedelta(hours=3))
    assert later["considered_sample_ids"] == ["early", "late"]
    assert later["by_material"]["M"]["status"] == "sufficient"


def test_gate_overrides_automated_action_and_writes_missing_classes():
    candidates = [_candidate("C-HIGH", "M", 42.0)]
    rows_by_case = {"C-HIGH": candidates[0]}
    snap = coverage_snapshot(candidates, [{"id": "s", "material": "M", "chip_um": 28.0}])
    items = [{
        "case_id": "C-HIGH", "material": "M",
        "model_disposition": "retire", "model_confidence": 0.91,
        "action": "送报废复核", "reason": None,
    }]
    gated_items, count = apply_coverage_gate(items, rows_by_case, snap)
    assert count == 1
    item = gated_items[0]
    assert item["action"] == MANUAL_ACTION
    assert item["previous_action"] == "送报废复核"
    assert item["coverage_status"] == "insufficient"
    assert any("高崩边段" in label for label in item["missing_sample_classes"])
    assert "缺" in item["reason"] and "全体准确率" in item["reason"]


def test_gate_keeps_support_block_and_enriches_manual_item():
    candidates = [_candidate("C-UNK", "未知材料", 40.0)]
    rows_by_case = {"C-UNK": candidates[0]}
    snap = coverage_snapshot(candidates, [])
    items = [
        {"case_id": "C-UNK", "material": "未知材料", "model_disposition": None,
         "action": "补台架标样", "reason": "材料未收录或参考样本不足"},
        {"case_id": "C-LOW", "material": "M", "model_disposition": "regrind",
         "action": MANUAL_ACTION, "reason": "模型分线票率不足"},
    ]
    rows_by_case["C-LOW"] = _candidate("C-LOW", "M", 26.0)
    snap2 = coverage_snapshot([candidates[0], rows_by_case["C-LOW"]],
                              [{"id": "s", "material": "M", "chip_um": 9.0}])
    gated, count = apply_coverage_gate(items, rows_by_case, snap2)
    assert count == 0
    by_case = {item["case_id"]: item for item in gated}
    assert by_case["C-UNK"]["action"] == "补台架标样"
    assert "coverage_note" in by_case["C-UNK"]
    assert by_case["C-LOW"]["action"] == MANUAL_ACTION
    assert "模型分线票率不足" in by_case["C-LOW"]["reason"]
    assert "中崩边段" in by_case["C-LOW"]["reason"]


def test_build_board_reallocates_regrind_budget_after_gate():
    rows = [
        {"case_id": "R1", "cohort": "history", "shift_lot": "H1", "material": "M",
         "chip_um": 8.0},
        _candidate("R1", "M", 8.0),
        _candidate("H1", "M", 42.0),
    ]
    run_result = {"items": [
        {"case_id": "R1", "material": "M", "model_disposition": "regrind",
         "model_confidence": 0.9, "planned_regrind_minutes": 6,
         "action": "本班再研", "bench_start_minute": 0, "bench_end_minute": 6, "reason": None},
        {"case_id": "H1", "material": "M", "model_disposition": "retire",
         "model_confidence": 0.9, "planned_regrind_minutes": None,
         "action": "送报废复核", "reason": None},
    ]}
    # M 只有低段样本：R1(低) 覆盖；H1(高) 缺高段 → 转人工。
    samples = [{"id": "s1", "material": "M", "chip_um": 9.0}]
    board = build_next_shift_list(run_result, rows, samples,
                                  target_shift="NEXT", bench_minutes=11)
    by_case = {item["case_id"]: item for item in board["items"]}
    assert by_case["R1"]["action"] == "本班再研"
    assert by_case["R1"]["bench_start_minute"] == 0
    assert by_case["R1"]["bench_end_minute"] == 6
    assert by_case["H1"]["action"] == MANUAL_ACTION
    assert board["metrics"]["coverage_gated_to_manual"] == 1
    assert board["metrics"]["planned_regrind"] == 1
    assert board["metrics"]["bench_used"] == 6
    assert board["coverage"]["retest_samples_considered"] == 1
