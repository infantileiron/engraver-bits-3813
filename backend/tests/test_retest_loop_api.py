"""端到端：再研工位复测回传 → 覆盖缺口 → 下一班清单 → 签发导出。

对应任务条款：
- 只回传已再研刀尖；非法/未再研引用 422；
- 回执重试幂等、同事件重复不重复计样；
- 同一刀尖再次再研生成独立事件/样本，新结果不回填旧样本；
- 中段集中、高崩边候选 → 材料转人工复判并写明缺类；
- 复测样本只作覆盖统计，不产出全体准确率；
- 晚到记录按 cutoff 只进入之后的清单，已建清单快照不变；
- 清单签发后可导出，CSV 带 regrind_id。
"""

import csv
import io

from src.business.demo import rows as demo_rows
from src.csv_input import FIELDS


def drain_worker(max_jobs=30):
    """同步执行 worker 队列，直到没有可认领的 run（测试中替代后台 worker）。"""
    from src.worker import process_once

    processed = 0
    for _ in range(max_jobs):
        if not process_once():
            break
        processed += 1
    return processed


def submit_succeeded_run(client, auth, dataset_id, options=None):
    response = client.post(
        "/api/runs",
        json={"dataset_id": dataset_id, "options": options or {}},
        headers=auth,
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    drain_worker()
    status = client.get(f"/api/runs/{run_id}", headers=auth)
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["status"] == "succeeded", f"run {run_id} failed: {body.get('error')}"
    return run_id


def build_custom_dataset_csv():
    """复用 demo 历史（满足班次/类别足量约束），替换为场景候选。"""
    records = demo_rows()
    custom_candidates = [
        {"case_id": "T-HIGH-01", "cohort": "candidate", "shift_lot": "DEC-NEXT",
         "material": "椴木余板", "radius_um": 54.0, "chip_um": 42.0,
         "force_rise_pct": 41.0, "runout_um": 10.0, "cycles": 3, "disposition": None},
        {"case_id": "T-MID-01", "cohort": "candidate", "shift_lot": "DEC-NEXT",
         "material": "桦木夹板", "radius_um": 36.0, "chip_um": 26.0,
         "force_rise_pct": 15.0, "runout_um": 7.0, "cycles": 1, "disposition": None},
        {"case_id": "T-LOW-01", "cohort": "candidate", "shift_lot": "DEC-NEXT",
         "material": "软木纤维板", "radius_um": 31.0, "chip_um": 8.0,
         "force_rise_pct": 15.0, "runout_um": 6.0, "cycles": 1, "disposition": None},
    ]
    records = [r for r in records if r["cohort"] == "history"] + custom_candidates
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=list(FIELDS))
    writer.writeheader()
    for record in records:
        writer.writerow({key: ("" if record.get(key) is None else record.get(key, ""))
                         for key in FIELDS})
    return buffer.getvalue().encode("utf-8-sig")


def upload_custom_dataset(client, analyst_headers):
    response = client.post(
        "/api/datasets",
        content=build_custom_dataset_csv(),
        headers={**analyst_headers, "Content-Type": "text/csv",
                 "X-Dataset-Name": "e2e-coverage-scenario"},
    )
    assert response.status_code in (200, 201), response.text
    return response.json()["dataset"]["id"]


def approve_plan(client, reviewer_headers, run_id, note="班长核对再研名额并签发"):
    response = client.post(
        f"/api/plans/{run_id}/review",
        json={"decision": "approved", "note": note},
        headers=reviewer_headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def event_map(client, headers, case_id=None):
    params = {"case_id": case_id} if case_id else {}
    response = client.get("/api/regrinds", params=params, headers=headers)
    assert response.status_code == 200, response.text
    return {event["case_id"]: event for event in response.json()["events"]}


def latest_event(client, headers, case_id):
    """台账按 created_at 倒序返回，取该刀尖最新一次再研事件。"""
    response = client.get("/api/regrinds", params={"case_id": case_id}, headers=headers)
    assert response.status_code == 200, response.text
    events = response.json()["events"]
    assert events, f"no regrind event for {case_id}"
    return events[0]


def post_retests(client, headers, lines, receipt=None, idem_key=None):
    body = {"samples": lines}
    if receipt is not None:
        body["receipt_id"] = receipt
    headers = dict(headers)
    if idem_key is not None:
        headers["Idempotency-Key"] = idem_key
    return client.post("/api/retests", json=body, headers=headers)


def retest_line(event, chip, **overrides):
    line = {
        "regrind_id": event["id"],
        "case_id": event["case_id"],
        "radius_um": 34.0, "chip_um": chip, "force_rise_pct": 14.0,
        "runout_um": 7.0, "verdict": "pass",
    }
    line.update(overrides)
    return line


def test_full_retest_to_next_board_loop(client, headers, seeded):
    analyst = headers.for_role("analyst")
    reviewer = headers.for_role("reviewer")
    viewer = headers.for_role("viewer")
    station = headers.for_role("station")

    demo_dataset_id = seeded["dataset_id"]

    # ---- 1. 三轮 demo run 签发，为 RG-P01/RG-P02/RG-P06 产生逐次再研事件 ----
    run_a = submit_succeeded_run(client, analyst, demo_dataset_id, {"bench_minutes": 180})
    approve_plan(client, reviewer, run_a)
    events_a = event_map(client, analyst)
    assert {"RG-P01", "RG-P02", "RG-P06"} <= set(events_a)
    rg02_seq1 = events_a["RG-P02"]
    rg01_seq1 = events_a["RG-P01"]
    rg06_seq1 = events_a["RG-P06"]
    assert rg02_seq1["regrind_seq"] == 1
    assert rg02_seq1["shift_code"] == "DEC-DAY"

    run_b = submit_succeeded_run(client, analyst, demo_dataset_id, {"bench_minutes": 180})
    approve_plan(client, reviewer, run_b)
    rg02_seq2 = latest_event(client, analyst, "RG-P02")
    assert rg02_seq2["id"] != rg02_seq1["id"]
    assert rg02_seq2["regrind_seq"] == 2

    # ---- 2. 第一批复测：椴木集中中段、桦木集中低段、软木低段 ----
    batch1 = [
        retest_line(rg02_seq1, 28.0),          # 椴木 中崩边
        retest_line(rg01_seq1, 9.0),            # 桦木 低崩边
        retest_line(rg06_seq1, 8.5),            # 软木 低崩边
    ]
    resp = post_retests(client, analyst, batch1, receipt="RCP-BATCH-1")
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["accepted"] == 3 and body["duplicated"] == 0
    assert body["replayed"] is False

    # 同一回执重试：幂等返回，不新增样本
    retry = post_retests(client, analyst, batch1, receipt="RCP-BATCH-1")
    assert retry.status_code == 200, retry.text
    assert retry.json()["replayed"] is True
    assert retry.json()["accepted"] == 3

    # 同一载荷改用幂等头重发（无 receipt）：样本级唯一约束挡住重复计样
    header_retry = post_retests(client, analyst, batch1, idem_key="IDEM-HEADER-1")
    assert header_retry.status_code == 201, header_retry.text
    hb = header_retry.json()
    assert hb["accepted"] == 0 and hb["duplicated"] == 3
    header_replay = post_retests(client, analyst, batch1, idem_key="IDEM-HEADER-1")
    assert header_replay.status_code == 200
    assert header_replay.json()["replayed"] is True

    # ---- 3. 第二批复测（同一支刀尖的第二次再研事件，独立样本）----
    rg01_seq2 = latest_event(client, analyst, "RG-P01")
    rg06_seq2 = latest_event(client, analyst, "RG-P06")
    batch2 = [
        retest_line(rg02_seq2, 30.0),          # 椴木 中
        retest_line(rg01_seq2, 11.0),           # 桦木 低
        retest_line(rg06_seq2, 9.0),           # 软木 低
    ]
    resp2 = post_retests(client, analyst, batch2, receipt="RCP-BATCH-2")
    assert resp2.status_code == 201, resp2.text
    assert resp2.json()["accepted"] == 3

    samples = client.get("/api/retests/samples", headers=analyst).json()
    assert samples["count"] == 6
    rg02_samples = [s for s in samples["samples"] if s["case_id"] == "RG-P02"]
    assert {s["chip_um"] for s in rg02_samples} == {28.0, 30.0}
    assert len({s["regrind_id"] for s in rg02_samples}) == 2

    # ---- 4. 非法回传：未再研事件 / case 不匹配，一律 422 且不落库 ----
    bad_unknown = post_retests(
        client, analyst, [retest_line({"id": "a" * 32, "case_id": "RG-X"}, 10.0)],
        receipt="RCP-BAD-1",
    )
    assert bad_unknown.status_code == 422
    bad_mismatch = post_retests(
        client, analyst,
        [retest_line(rg02_seq1, 10.0, case_id="RG-P01")],
        receipt="RCP-BAD-2",
    )
    assert bad_mismatch.status_code == 422
    # 对已采样事件不带回执重发：duplicate，不增加样本
    dup_again = post_retests(
        client, analyst, [retest_line(rg02_seq1, 28.0)], receipt="RCP-DUP-NOKEY"
    )
    assert dup_again.status_code == 201
    assert dup_again.json()["accepted"] == 0 and dup_again.json()["duplicated"] == 1
    assert client.get("/api/retests/samples", headers=analyst).json()["count"] == 6

    # station 角色也可读取台账并回传（权限面）
    assert client.get("/api/regrinds", headers=station).status_code == 200

    # ---- 5. 上传下一班候选 CSV 并计算 ----
    custom_dataset_id = upload_custom_dataset(client, analyst)
    run_c = submit_succeeded_run(client, analyst, custom_dataset_id, {"bench_minutes": 180})

    # ---- 6. 生成下一班清单（截止=现在，纳入前 6 条样本）----
    board_resp = client.post(
        "/api/shift-boards",
        json={"run_id": run_c, "bench_minutes": 180, "target_shift": "DEC-NEXT"},
        headers=analyst,
    )
    assert board_resp.status_code == 201, board_resp.text
    board1 = board_resp.json()
    board1_id = board1["id"]
    assert board1["status"] == "draft"
    board_list = client.get("/api/shift-boards", headers=analyst)
    assert board_list.status_code == 200
    assert any(board["id"] == board1_id for board in board_list.json())
    metrics1 = board1["metrics"]
    assert metrics1["retest_samples_considered"] == 6
    assert metrics1["materials_insufficient"] == 2
    assert metrics1["coverage_gated_to_manual"] == 2

    items = {item["case_id"]: item for item in board1["items"]}
    high = items["T-HIGH-01"]
    assert high["action"] == "刀具班人工复判"
    assert high["previous_action"] == "送报废复核"
    assert high["coverage_status"] == "insufficient"
    assert any("高崩边段" in label for label in high["missing_sample_classes"])
    assert "缺" in high["reason"] and "椴木余板" in high["reason"]
    assert "全体准确率" in high["reason"]

    mid = items["T-MID-01"]
    assert mid["action"] == "刀具班人工复判"
    assert any("中崩边段" in label for label in mid["missing_sample_classes"])
    assert "桦木夹板" in mid["reason"]

    low = items["T-LOW-01"]
    assert low["coverage_status"] == "covered"
    assert low["action"] == "本班再研"
    assert low.get("missing_sample_classes") is None

    gap_materials = {(g["material"], g["band_code"]) for g in board1["coverage"]["material_gaps"]}
    assert ("椴木余板", "chip_high") in gap_materials
    assert ("桦木夹板", "chip_mid") in gap_materials
    # 清单指标中不允许出现被误当作全体准确率的 accuracy 字段
    assert "accuracy" not in metrics1
    assert board1["coverage"]["scope"] == "retest_samples_only"

    # 权限：viewer / reviewer 不能创建清单
    assert client.post("/api/shift-boards", json={"run_id": run_c}, headers=viewer).status_code == 403
    assert client.post("/api/shift-boards", json={"run_id": run_c}, headers=reviewer).status_code == 403

    # ---- 7. 晚到的复测：第三轮再研事件（含高崩边样本）在 board1 之后回传 ----
    run_d = submit_succeeded_run(client, analyst, demo_dataset_id, {"bench_minutes": 180})
    approve_plan(client, reviewer, run_d)
    rg02_seq3 = latest_event(client, analyst, "RG-P02")
    rg01_seq3 = latest_event(client, analyst, "RG-P01")
    rg06_seq3 = latest_event(client, analyst, "RG-P06")
    late_batch = [
        retest_line(rg02_seq3, 40.0),         # 椴木 高崩边（晚到）
        retest_line(rg01_seq3, 10.0),          # 桦木 低
        retest_line(rg06_seq3, 8.0),           # 软木 低
    ]
    late_resp = post_retests(client, station, late_batch, receipt="RCP-LATE-1")
    assert late_resp.status_code == 201, late_resp.text
    assert late_resp.json()["accepted"] == 3
    assert client.get("/api/retests/samples", headers=analyst).json()["count"] == 9

    # 同一支刀尖三次再研 → 三个独立事件、三条样本，seq 递增且首条不被回填
    rg02_events = client.get("/api/regrinds", params={"case_id": "RG-P02"},
                             headers=analyst).json()["events"]
    assert len(rg02_events) == 3
    assert sorted(e["regrind_seq"] for e in rg02_events) == [1, 2, 3]
    rg02_samples = [s for s in client.get("/api/retests/samples", headers=analyst).json()["samples"]
                     if s["case_id"] == "RG-P02"]
    by_seq = {s["regrind_seq"]: s for s in rg02_samples}
    assert {seq: by_seq[seq]["chip_um"] for seq in (1, 2, 3)} == {1: 28.0, 2: 30.0, 3: 40.0}
    assert len({s["regrind_id"] for s in rg02_samples}) == 3

    # ---- 8. 用 board1 的截止时间重建清单：晚到样本被排除，缺口依旧 ----
    cutoff = board1["cutoff_at"]
    board2_resp = client.post(
        "/api/shift-boards",
        json={"run_id": run_c, "bench_minutes": 180, "target_shift": "DEC-NEXT",
              "cutoff_at": cutoff},
        headers=analyst,
    )
    assert board2_resp.status_code == 201, board2_resp.text
    board2 = board2_resp.json()
    assert board2["metrics"]["retest_samples_considered"] == 6
    assert board2["metrics"]["retest_samples_excluded_late"] == 3
    b2_items = {i["case_id"]: i for i in board2["items"]}
    assert b2_items["T-HIGH-01"]["action"] == "刀具班人工复判"

    # board1 快照不受晚到记录影响
    board1_again = client.get(f"/api/shift-boards/{board1_id}", headers=viewer).json()
    assert board1_again["metrics"]["retest_samples_considered"] == 6
    assert board1_again["items"][0]["case_id"] is not None
    b1_high = {i["case_id"]: i for i in board1_again["items"]}["T-HIGH-01"]
    assert b1_high["action"] == "刀具班人工复判"

    # 新清单（截止=现在）纳入晚到的高段样本 → 椴木高段覆盖，T-HIGH 不再被闸门拦截
    board3_resp = client.post(
        "/api/shift-boards",
        json={"run_id": run_c, "bench_minutes": 180, "target_shift": "DEC-NEXT"},
        headers=analyst,
    )
    assert board3_resp.status_code == 201
    board3 = board3_resp.json()
    assert board3["metrics"]["retest_samples_considered"] == 9
    b3_items = {i["case_id"]: i for i in board3["items"]}
    assert b3_items["T-HIGH-01"]["coverage_status"] == "covered"
    assert b3_items["T-HIGH-01"]["action"] == "送报废复核"

    # ---- 9. 签发 board1：权限、重复签发 409、导出 CSV ----
    assert client.post(f"/api/shift-boards/{board1_id}/review",
                       json={"decision": "approved", "note": "班长核对缺类后签发"},
                       headers=analyst).status_code == 403
    assert client.post(f"/api/shift-boards/{board1_id}/review",
                       json={"decision": "approved", "note": "班长核对缺类后签发"},
                       headers=viewer).status_code == 403
    review_resp = client.post(
        f"/api/shift-boards/{board1_id}/review",
        json={"decision": "approved", "note": "班长核对缺类后签发"},
        headers=reviewer,
    )
    assert review_resp.status_code == 201, review_resp.text
    assert review_resp.json()["decision"] == "approved"
    dup_review = client.post(
        f"/api/shift-boards/{board1_id}/review",
        json={"decision": "returned", "note": "重复签发应被拒绝"},
        headers=reviewer,
    )
    assert dup_review.status_code == 409

    # 未签发的 board3 不可导出
    assert client.get(f"/api/shift-boards/{board3['id']}/export",
                      headers=viewer).status_code == 409

    export = client.get(f"/api/shift-boards/{board1_id}/export", headers=viewer)
    assert export.status_code == 200, export.text
    assert "text/csv" in export.headers["content-type"]
    csv_text = export.content.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(csv_text))
    header = reader.fieldnames
    assert "regrind_id" in header and "action" in header
    exported = {row["case_id"]: row for row in reader}
    # T-LOW-01 在签发时成为 board 再研事件，导出携带 regrind_id
    assert len(exported["T-LOW-01"]["regrind_id"]) == 32
    assert exported["T-HIGH-01"]["action"] == "刀具班人工复判"
    assert "高崩边段" in exported["T-HIGH-01"]["reason"]

    # 清单签发后产生了 board 来源的再研事件，工位可据此回传
    board_events = client.get("/api/regrinds",
                              params={"shift_code": "DEC-NEXT"}, headers=analyst).json()["events"]
    board_event_cases = {e["case_id"] for e in board_events}
    assert "T-LOW-01" in board_event_cases

    # ---- 10. 既有 plan 导出仍带 regrind_id，且未签发 run 不可导出 ----
    plan_export = client.get(f"/api/plans/{run_a}/export", headers=viewer)
    assert plan_export.status_code == 200, plan_export.text
    plan_csv = plan_export.content.decode("utf-8-sig")
    plan_rows = {row["case_id"]: row for row in csv.DictReader(io.StringIO(plan_csv))}
    assert len(plan_rows["RG-P01"]["regrind_id"]) == 32
    assert len(plan_rows["RG-P02"]["regrind_id"]) == 32
    assert client.get(f"/api/plans/{run_c}/export", headers=viewer).status_code == 409

    # ---- 11. 审计链可查 ----
    audit = client.get("/api/audit", headers=reviewer)
    assert audit.status_code == 200
    events_names = {e["event"] for e in audit.json()}
    assert {"retest_received", "regrind_issued", "shift_board_created",
            "shift_board_approved", "shift_board_exported", "plan_exported"} <= events_names
