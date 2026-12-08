"""已签发再研任务台账：每支刀尖的每一次再研都是独立事件。

再研工位的复测回传只能引用这里的事件 id（``regrind_id``）。同一 ``case_id``
再次再研时新增一行、``regrind_seq`` 递增；旧事件及其复测样本保持不变，
新复测结果因此不可能回填到上一次样本。
"""

from uuid import uuid4

from sqlalchemy import (
    Column, DateTime, ForeignKey, Integer, String, Table, UniqueConstraint, and_, func, select,
)
from sqlalchemy.dialects.postgresql import insert

from src.audit import record
from src.runs import runs
from src.storage import metadata

regrind_events = Table(
    "regrind_events", metadata,
    Column("id", String(32), primary_key=True),
    # plan：来自已签发的分线 run；board：来自已签发的下一班清单。
    Column("source_kind", String(10), nullable=False, index=True),
    Column("source_id", String(32), nullable=False, index=True),
    Column("run_id", ForeignKey(runs.c.id), nullable=True, index=True),
    Column("board_id", ForeignKey("shift_boards.id"), nullable=True, index=True),
    Column("case_id", String(150), nullable=False, index=True),
    Column("material", String(150), nullable=False),
    Column("shift_code", String(150), nullable=False, index=True),
    Column("regrind_seq", Integer, nullable=False),
    Column("planned_minutes", Integer),
    Column("bench_start_minute", Integer),
    Column("bench_end_minute", Integer),
    Column("status", String(20), nullable=False, server_default="dispatched"),
    Column("issued_by", String(150), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    UniqueConstraint("source_kind", "source_id", "case_id",
                     name="uq_regrind_source_case"),
)

PUBLIC = ("id", "source_kind", "source_id", "run_id", "board_id", "case_id", "material",
          "shift_code", "regrind_seq", "planned_minutes", "bench_start_minute",
          "bench_end_minute", "status", "issued_by", "created_at")


def _event_dict(row):
    return {key: row[key] for key in PUBLIC}


def issue_events(conn, *, source_kind, source_id, items, shift_code, actor,
                 run_id=None, board_id=None):
    """为清单中所有 ``本班再研`` 条目创建再研事件（调用方负责事务）。

    返回新建事件 dict 列表。按 case_id 计算历史事件数得到本次再研序号，
    保证同一支刀尖再次再研时序号递增且与旧样本隔离。
    """
    created = []
    for item in items:
        if item.get("action") != "本班再研":
            continue
        case_id = item["case_id"]
        prior = conn.execute(
            select(func.count()).select_from(regrind_events)
            .where(regrind_events.c.case_id == case_id)
        ).scalar_one()
        event_id = uuid4().hex
        values = {
            "id": event_id,
            "source_kind": source_kind,
            "source_id": source_id,
            "run_id": run_id,
            "board_id": board_id,
            "case_id": case_id,
            "material": item["material"],
            "shift_code": shift_code,
            "regrind_seq": int(prior) + 1,
            "planned_minutes": item.get("planned_regrind_minutes"),
            "bench_start_minute": item.get("bench_start_minute"),
            "bench_end_minute": item.get("bench_end_minute"),
            "status": "dispatched",
            "issued_by": actor,
        }
        conn.execute(regrind_events.insert().values(**values))
        created.append(values)
    if created:
        record(conn, actor, "regrind_issued", source_id)
    return created


def get_event(conn, event_id):
    row = conn.execute(
        select(regrind_events).where(regrind_events.c.id == event_id)
    ).mappings().one_or_none()
    return dict(row) if row is not None else None


def list_events(conn, case_id=None, shift_code=None, limit=200, offset=0):
    query = select(regrind_events)
    if case_id:
        query = query.where(regrind_events.c.case_id == case_id)
    if shift_code:
        query = query.where(regrind_events.c.shift_code == shift_code)
    query = (query.order_by(regrind_events.c.created_at.desc(), regrind_events.c.id)
             .limit(limit).offset(offset))
    return [dict(row) for row in conn.execute(query).mappings()]


def event_regrind_map(conn, *, source_kind, source_id):
    """导出 CSV 时把来源清单的 case_id 映射到本次签发的 regrind_id。"""
    rows = conn.execute(
        select(regrind_events.c.case_id, regrind_events.c.id)
        .where(and_(regrind_events.c.source_kind == source_kind,
                    regrind_events.c.source_id == source_id))
    ).all()
    return {case_id: event_id for case_id, event_id in rows}
