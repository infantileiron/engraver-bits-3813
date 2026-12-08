"""再研工位复测回传的持久化与幂等摄入。

两层去重，保证“同一次再研的复测回传重试不能重复计样”：

* 批次级：请求携带 ``receipt_id``（或 ``Idempotency-Key`` 头）时，同一回执
  重放直接返回首次响应，不写任何新样本；同键不同载荷返回 409。
* 样本级：``retest_samples.regrind_id`` 上有唯一约束——同一次再研事件只允许
  一条复测样本。即使工位不带回执键重发，冲突行也计为 ``duplicate`` 而不是
  第二条样本。

同一支刀尖再次再研对应新的 ``regrind_id``，因此其新复测落在新样本行上，
绝不覆盖旧事件的样本。
"""

import hashlib
import json
import math
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import JSON, Column, DateTime, Float, ForeignKey, Integer, String, Table, func, select
from sqlalchemy.dialects.postgresql import insert

from src.audit import record
from src.business.measurement import MAXIMA
from src.regrinds import get_event, regrind_events
from src.storage import metadata

retest_batches = Table(
    "retest_batches", metadata,
    Column("id", String(32), primary_key=True),
    Column("receipt_key", String(128), unique=True),
    Column("station", String(150)),
    Column("shift_code", String(150)),
    Column("actor", String(150), nullable=False),
    Column("payload_hash", String(64), nullable=False),
    Column("line_count", Integer, nullable=False),
    Column("accepted_count", Integer, nullable=False, server_default="0"),
    Column("duplicate_count", Integer, nullable=False, server_default="0"),
    Column("response", JSON),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)

retest_samples = Table(
    "retest_samples", metadata,
    Column("id", String(32), primary_key=True),
    Column("batch_id", ForeignKey(retest_batches.c.id), index=True, nullable=False),
    Column("regrind_id", ForeignKey(regrind_events.c.id), unique=True, nullable=False),
    Column("case_id", String(150), nullable=False, index=True),
    Column("material", String(150), nullable=False, index=True),
    Column("regrind_seq", Integer, nullable=False),
    Column("shift_code", String(150), nullable=False, index=True),
    Column("radius_um", Float, nullable=False),
    Column("chip_um", Float, nullable=False),
    Column("force_rise_pct", Float, nullable=False),
    Column("runout_um", Float, nullable=False),
    Column("verdict", String(20)),
    Column("measured_at", DateTime(timezone=True)),
    Column("note", String(500)),
    Column("received_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)

SAMPLE_PUBLIC = ("id", "batch_id", "regrind_id", "case_id", "material", "regrind_seq",
                 "shift_code", "radius_um", "chip_um", "force_rise_pct", "runout_um",
                 "verdict", "measured_at", "note", "received_at")
BATCH_PUBLIC = ("id", "receipt_key", "station", "shift_code", "actor", "payload_hash",
                 "line_count", "accepted_count", "duplicate_count", "created_at")


def payload_fingerprint(submission):
    payload = [line.model_dump(mode="json") for line in submission.samples]
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _validate_measurements(line):
    for field in ("radius_um", "chip_um", "force_rise_pct", "runout_um"):
        value = getattr(line, field)
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            raise HTTPException(422, f"复测 {line.regrind_id} 的 {field} 必须是有限数值")
        if not 0 <= float(value) <= MAXIMA[field]:
            raise HTTPException(422, f"复测 {line.regrind_id} 的 {field} 超出台架登记上限")
    if line.verdict is not None and line.verdict not in ("pass", "fail", "recheck"):
        raise HTTPException(422, f"复测 {line.regrind_id} 的 verdict 非法")


def _replay_response(batch_row):
    response = dict(batch_row["response"])
    response["replayed"] = True
    return response


def ingest_retests(conn, submission, actor, idempotency_key=None):
    """在调用方事务内摄入一批复测。返回 ``(response, replayed)``。"""
    receipt = (submission.receipt_id or idempotency_key or "").strip() or None
    fingerprint = payload_fingerprint(submission)

    if receipt is not None:
        existing = conn.execute(
            select(retest_batches).where(retest_batches.c.receipt_key == receipt)
        ).mappings().one_or_none()
        if existing is not None:
            if existing["payload_hash"] != fingerprint:
                raise HTTPException(409, "同一回执号携带了不同的复测载荷，拒绝幂等复用")
            return _replay_response(existing), True

    # 先逐条校验：必须引用已签发的再研事件，且 case_id 一致、测量值合法。
    validated = []
    for line in submission.samples:
        _validate_measurements(line)
        event = get_event(conn, line.regrind_id)
        if event is None:
            raise HTTPException(
                422,
                f"regrind_id {line.regrind_id} 不属于任何已签发再研事件："
                "再研工位只能回传实际再研过的刀尖复测结果",
            )
        if line.case_id and line.case_id != event["case_id"]:
            raise HTTPException(
                422,
                f"regrind_id {line.regrind_id} 对应 {event['case_id']}，"
                f"与回传 case_id {line.case_id} 不一致",
            )
        validated.append((line, event))

    batch_id = uuid4().hex
    conn.execute(retest_batches.insert().values(
        id=batch_id, receipt_key=receipt, station=submission.station,
        shift_code=submission.shift_code, actor=actor, payload_hash=fingerprint,
        line_count=len(validated), accepted_count=0, duplicate_count=0, response=None,
    ))

    lines_out = []
    accepted = 0
    duplicated = 0
    for line, event in validated:
        sample_id = uuid4().hex
        insert_stmt = insert(retest_samples).values(
            id=sample_id, batch_id=batch_id, regrind_id=event["id"],
            case_id=event["case_id"], material=event["material"],
            regrind_seq=event["regrind_seq"], shift_code=event["shift_code"],
            radius_um=float(line.radius_um), chip_um=float(line.chip_um),
            force_rise_pct=float(line.force_rise_pct), runout_um=float(line.runout_um),
            verdict=line.verdict, measured_at=line.measured_at, note=line.note,
        ).on_conflict_do_nothing(index_elements=[retest_samples.c.regrind_id]) \
         .returning(retest_samples.c.id)
        saved = conn.execute(insert_stmt).one_or_none()
        if saved is None:
            duplicated += 1
            lines_out.append({
                "regrind_id": event["id"], "case_id": event["case_id"],
                "regrind_seq": event["regrind_seq"], "status": "duplicate",
                "message": "该次再研已有复测样本，重试未重复计样",
            })
            continue
        accepted += 1
        conn.execute(
            regrind_events.update().where(regrind_events.c.id == event["id"])
            .values(status="retested")
        )
        lines_out.append({
            "sample_id": sample_id, "regrind_id": event["id"], "case_id": event["case_id"],
            "regrind_seq": event["regrind_seq"], "status": "accepted",
        })

    response = {
        "batch_id": batch_id,
        "receipt_key": receipt,
        "replayed": False,
        "accepted": accepted,
        "duplicated": duplicated,
        "line_count": len(validated),
        "lines": lines_out,
        "notice": ("复测回传仅覆盖已再研刀尖，属于选择性小样本；覆盖分析按材料×测量段统计，"
                   "不得据此宣称材料或模型的全体准确率"),
    }
    conn.execute(retest_batches.update().where(retest_batches.c.id == batch_id).values(
        accepted_count=accepted, duplicate_count=duplicated, response=response,
    ))
    record(conn, actor, "retest_received", batch_id)
    return response, False


def list_samples(conn, material=None, shift_code=None, limit=None):
    query = select(retest_samples)
    if material:
        query = query.where(retest_samples.c.material == material)
    if shift_code:
        query = query.where(retest_samples.c.shift_code == shift_code)
    query = query.order_by(retest_samples.c.received_at.desc(), retest_samples.c.id)
    if limit is not None:
        query = query.limit(limit)
    return [dict(row) for row in conn.execute(query).mappings()]


def list_batches(conn, limit=30, offset=0):
    fields = [retest_batches.c[key] for key in BATCH_PUBLIC]
    query = (select(*fields).order_by(retest_batches.c.created_at.desc(), retest_batches.c.id)
             .limit(limit).offset(offset))
    return [dict(row) for row in conn.execute(query).mappings()]


def read_batch(conn, batch_id):
    row = conn.execute(
        select(retest_batches).where(retest_batches.c.id == batch_id)
    ).mappings().one_or_none()
    return dict(row) if row is not None else None
