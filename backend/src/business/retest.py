"""再研复测回传的样本覆盖分析与下一班清单生成（纯业务逻辑，无数据库依赖）。

业务约束（见任务说明）：

1. 再研工位只回传“再研过的刀尖”的复测结果，每条复测样本绑定唯一一次再研事件
   （``regrind_id``）。同一支刀尖再次再研会产生新的事件与新样本，新结果不得
   回填到上一次事件的样本。
2. 复测样本是再研后的选择性小样本，不能把样本合格率当成材料/模型的全体准确率。
   本模块只做“材料 × 测量段”的覆盖度与缺口统计，并随清单携带样本范围声明。
3. 材料复测可能集中在中段（如中崩边），而下一班候选可能落在缺样段（如高崩边）。
   按崩边量把样本与候选归入同一套测量段，缺哪类样本就明确写出哪一类。
4. 覆盖不足材料中、落在缺样段的候选，在被生成的下一班清单里转“刀具班人工复判”。
5. 晚到的复测记录由调用方按截止时间（``cutoff_at``）排除；已签发清单是冻结快照，
   晚到记录只会进入之后生成的下一班清单。
"""

from datetime import datetime, timezone

from .bench import allocate
from .measurement import MAXIMA

# 崩边（chip_um）测量段：边界与演示数据的自然簇（再研≈8、夹持≈5、报废≈37）对齐，
# 35 μm 以上即高崩边段。阈值集中声明，便于班组按工艺调整后同步文档。
CHIP_BANDS = (
    {"code": "chip_low", "label": "低崩边段", "range": "chip_um < 20 μm",
     "lower": 0.0, "upper": 20.0},
    {"code": "chip_mid", "label": "中崩边段", "range": "20 ≤ chip_um < 35 μm",
     "lower": 20.0, "upper": 35.0},
    {"code": "chip_high", "label": "高崩边段", "range": "chip_um ≥ 35 μm",
     "lower": 35.0, "upper": None},
)
BAND_BY_CODE = {band["code"]: band for band in CHIP_BANDS}

# 每个候选所落测量段至少要有 1 支同段复测样本才算“该类样本不缺”。
# 数量少仍只代表样本，不构成准确率结论（见 SAMPLE_SCOPE_NOTICE）。
MIN_SAMPLES_PER_BAND = 1

SAMPLE_SCOPE_NOTICE = (
    "复测仅来自已签发再研刀尖的选择性小样本，覆盖统计只反映样本构成，"
    "不能当作材料或模型的全体准确率"
)

MANUAL_ACTION = "刀具班人工复判"


def as_utc(value):
    """把 datetime 归一为 timezone-aware UTC；naive 视为 UTC。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def chip_band(chip_um):
    """返回崩边量所属测量段定义；超出登记上限时交由输入校验报错。"""
    value = float(chip_um)
    if not (0.0 <= value <= MAXIMA["chip_um"]):
        raise ValueError(f"chip_um={chip_um} 超出台架登记上限")
    for band in CHIP_BANDS:
        upper = band["upper"]
        if value >= band["lower"] and (upper is None or value < upper):
            return band
    raise ValueError(f"chip_um={chip_um} 无法归入任何崩边测量段")


def _sample_received_at(sample):
    return as_utc(sample.get("received_at"))


def select_samples(samples, cutoff_at):
    """按开班截止时间筛选复测样本；``cutoff_at`` 为空时全部纳入。"""
    cutoff = as_utc(cutoff_at)
    selected = []
    for sample in samples:
        received = _sample_received_at(sample)
        if cutoff is not None and received is not None and received > cutoff:
            continue
        selected.append(sample)
    return selected


def coverage_snapshot(candidate_rows, samples, cutoff_at=None):
    """统计各材料在崩边段上的复测样本覆盖，并对照候选段找出缺样类别。

    返回可直接 JSON 序列化的快照 dict。``samples`` 中每条须含
    ``material``、``chip_um``，可选 ``id``/``received_at``。
    """
    considered = select_samples(samples, cutoff_at)

    band_counts = {}
    material_totals = {}
    for sample in considered:
        material = sample["material"]
        band = chip_band(sample["chip_um"])["code"]
        per_material = band_counts.setdefault(material, {code: 0 for code in BAND_BY_CODE})
        per_material[band] += 1
        material_totals[material] = material_totals.get(material, 0) + 1

    by_material = {}
    material_gaps = []
    for row in candidate_rows:
        material = row["material"]
        band = chip_band(row["chip_um"])
        report = by_material.setdefault(material, {
            "material": material,
            "sample_total": material_totals.get(material, 0),
            "bands": {code: {
                "code": code, "label": definition["label"], "range": definition["range"],
                "count": band_counts.get(material, {}).get(code, 0),
                "required_min": MIN_SAMPLES_PER_BAND,
            } for code, definition in BAND_BY_CODE.items()},
            "candidate_bands": [],
            "missing_bands": [],
            "status": "sufficient",
        })
        if band["code"] not in report["candidate_bands"]:
            report["candidate_bands"].append(band["code"])

    for material, report in by_material.items():
        for code in report["candidate_bands"]:
            cell = report["bands"][code]
            if cell["count"] < MIN_SAMPLES_PER_BAND:
                report["missing_bands"].append(code)
                material_gaps.append({
                    "material": material,
                    "band_code": code,
                    "band_label": cell["label"],
                    "band_range": cell["range"],
                    "sample_count": cell["count"],
                    "required_min": MIN_SAMPLES_PER_BAND,
                })
        report["status"] = "insufficient" if report["missing_bands"] else "sufficient"

    return {
        "scope": "retest_samples_only",
        "notice": SAMPLE_SCOPE_NOTICE,
        "cutoff_at": as_utc(cutoff_at).isoformat() if as_utc(cutoff_at) else None,
        "retest_samples_considered": len(considered),
        "retest_samples_excluded_late": len(samples) - len(considered),
        "band_policy": [
            {"code": b["code"], "label": b["label"], "range": b["range"],
             "lower": b["lower"], "upper": b["upper"]} for b in CHIP_BANDS
        ],
        "min_samples_per_band": MIN_SAMPLES_PER_BAND,
        "by_material": by_material,
        "material_gaps": material_gaps,
        "considered_sample_ids": [s.get("id") for s in considered],
    }


def gap_for_case(snapshot, row):
    """返回某候选所在崩边段的缺样描述；不缺返回 None。"""
    report = snapshot["by_material"].get(row["material"])
    if report is None:
        return None
    band = chip_band(row["chip_um"])
    if band["code"] in report["missing_bands"]:
        cell = report["bands"][band["code"]]
        present = [f"{item['label']}{item['count']}支"
                   for item in report["bands"].values() if item["count"] > 0]
        missing_labels = [f"{cell['label']}（{cell['range']}）"]
        reason = (
            f"复测样本覆盖不足：材料「{row['material']}」已回传复测集中在"
            f"{'、'.join(present) if present else '无任何同材料样本'}，"
            f"缺少{missing_labels[0]}样本（该段现有 {cell['count']} 支，"
            f"至少需 {cell['required_min']} 支）；{SAMPLE_SCOPE_NOTICE}"
        )
        return {
            "reason": reason,
            "missing_sample_classes": [f"{cell['label']}（{cell['range']}）"],
            "missing_band_code": band["code"],
            "retest_sample_count": report["sample_total"],
            "band_counts": {code: item["count"] for code, item in report["bands"].items()},
        }
    return None


def apply_coverage_gate(items, rows_by_case, snapshot):
    """把缺样材料中落在缺样段的候选转人工复判。

    已有更强业务拦截（未知材料/参考跨度外→补台架标样）的条目保留原动作，
    仅附加覆盖信息；已是人工复判（票率不足）的条目补充缺样说明。
    返回新的 items 列表（不修改入参之外的共享结构）。
    """
    result = []
    gated = 0
    for original in items:
        item = dict(original)
        row = rows_by_case.get(item["case_id"])
        gap = gap_for_case(snapshot, row) if row is not None else None
        if gap is None:
            item.setdefault("coverage_status", "covered")
            result.append(item)
            continue

        item["coverage_status"] = "insufficient"
        item["missing_sample_classes"] = gap["missing_sample_classes"]
        item["retest_sample_count"] = gap["retest_sample_count"]
        item["coverage_band_counts"] = gap["band_counts"]

        if item.get("action") == "补台架标样":
            # 参考跨度/未知材料拦截优先，保留补标样动作，附上复测缺口。
            item["coverage_note"] = gap["reason"]
        elif item.get("action") == MANUAL_ACTION:
            item["reason"] = f"{item.get('reason') or '模型分线票率不足'}；{gap['reason']}"
        else:
            item["previous_action"] = item.get("action")
            item["action"] = MANUAL_ACTION
            item["reason"] = gap["reason"]
            # 闸门拦截后不再占用下一班再研工位，清掉源 run 的排班时隙，
            # 避免导出清单里人工复判条目仍携带 bench 起止时间。
            item.pop("bench_start_minute", None)
            item.pop("bench_end_minute", None)
            gated += 1
        result.append(item)
    return result, gated


def build_next_shift_list(run_result, rows, samples, *, target_shift, cutoff_at=None,
                          bench_minutes=11):
    """依据某次成功计算的结果与累计复测样本，生成下一班清单。

    流程：覆盖快照 → 缺样段闸门转人工 → 对仍可自动再研排班的条目按本班
    再研分钟预算重新排班（``allocate``）。``cutoff_at`` 为空时取当前 UTC 时间。
    """
    cutoff_at = as_utc(cutoff_at) or datetime.now(timezone.utc)
    candidates = [row for row in rows if row.get("cohort") == "candidate"]
    if not candidates:
        raise ValueError("下一班清单缺少 candidate 行")
    rows_by_case = {row["case_id"]: row for row in rows}
    snapshot = coverage_snapshot(candidates, samples, cutoff_at=cutoff_at)
    items, gated = apply_coverage_gate(run_result["items"], rows_by_case, snapshot)

    # 源 run 的排班是上一轮预算下的结果；闸门之后，把仍属于再研路径的条目
    # 还原为“等待排班”，用下一班预算重新分配。
    scheduling_actions = {"等待再研排班", "本班再研", "顺延再研"}
    for item in items:
        if item.get("model_disposition") == "regrind" and item.get("action") in scheduling_actions:
            item["action"] = "等待再研排班"
            item.pop("bench_start_minute", None)
            item.pop("bench_end_minute", None)

    used_minutes = allocate(items, bench_minutes)
    manual_total = sum(item["action"] == MANUAL_ACTION for item in items)
    return {
        "target_shift": target_shift,
        "cutoff_at": cutoff_at,
        "coverage": snapshot,
        "items": items,
        "metrics": {
            "candidate_tips": len(items),
            "coverage_gated_to_manual": gated,
            "manual_review_total": manual_total,
            "materials_insufficient": len({g["material"] for g in snapshot["material_gaps"]}),
            "retest_samples_considered": snapshot["retest_samples_considered"],
            "retest_samples_excluded_late": snapshot["retest_samples_excluded_late"],
            "bench_budget": bench_minutes,
            "bench_used": used_minutes,
            "bench_remaining": bench_minutes - used_minutes,
            "planned_regrind": sum(item["action"] == "本班再研" for item in items),
            "sample_scope_notice": SAMPLE_SCOPE_NOTICE,
        },
    }


def default_target_shift(rows):
    """从候选行的 shift_lot 取众数作为下一班班次码。"""
    lots = [row["shift_lot"] for row in rows if row.get("cohort") == "candidate" and row.get("shift_lot")]
    if not lots:
        return "NEXT-SHIFT"
    return max(set(lots), key=lots.count)
