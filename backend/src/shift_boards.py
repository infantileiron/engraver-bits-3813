"""下一班清单（shift board）：开班前依据复测覆盖快照生成，签发后导出给工位。

每个 board 是一次不可变快照：生成时冻结覆盖统计与清单条目；之后到达的晚到
复测不会改写已生成/已签发的 board，只会被之后新建的 board 纳入。
"""

from uuid import uuid4
from datetime import datetime, timezone

from sqlalchemy import Column, DateTime, ForeignKey, JSON, String, Table, func, select
from sqlalchemy.dialects.postgresql import insert

from src.audit import record
from src.business.retest import as_utc, build_next_shift_list, default_target_shift
from src.retests import list_samples
from src.runs import runs
from src.storage import metadata

shift_boards = Table(
    "shift_boards", metadata,
    Column("id", String(32), primary_key=True),
    Column("target_shift", String(150), nullable=False, index=True),
    Column("source_run_id", ForeignKey(runs.c.id), nullable=False, index=True),
    Column("cutoff_at", DateTime(timezone=True), nullable=False),
    Column("bench_minutes", JSON, nullable=False),
    Column("coverage", JSON, nullable=False),
    Column("items", JSON, nullable=False),
    Column("metrics", JSON, nullable=False),
    Column("status", String(20), nullable=False, server_default="draft", index=True),
    Column("created_by", String(150), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)

board_reviews = Table(
    "board_reviews", metadata,
    Column("board_id", ForeignKey(shift_boards.c.id), primary_key=True),
    Column("reviewer", String(150), nullable=False),
    Column("decision", String(20), nullable=False),
    Column("note", String(500), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
)

PUBLIC = ("id", "target_shift", "source_run_id", "cutoff_at", "bench_minutes",
          "coverage", "items", "metrics", "status", "created_by", "created_at")
LIST_PUBLIC = ("id", "target_shift", "source_run_id", "cutoff_at", "status",
               "created_by", "created_at")


def create_board(conn, *, run, rows, actor, target_shift=None, cutoff_at=None,
                  bench_minutes=None):
    """从成功 run 的结果 + 截至 cutoff 的复测样本生成下一班清单。"""
    if bench_minutes is None:
        options = run.get("options") or {}
        candidate = options.get("bench_minutes", 11)
        bench_minutes = candidate if isinstance(candidate, int) and not isinstance(candidate, bool) else 11
    target = target_shift or default_target_shift(rows)
    cutoff = as_utc(cutoff_at) or datetime.now(timezone.utc)
    samples = list_samples(conn)
    built = build_next_shift_list(
        run["result"], rows, samples,
        target_shift=target, cutoff_at=cutoff, bench_minutes=bench_minutes,
    )
    board_id = uuid4().hex
    conn.execute(shift_boards.insert().values(
        id=board_id, target_shift=target, source_run_id=run["id"],
        cutoff_at=built["cutoff_at"], bench_minutes=bench_minutes,
        coverage=built["coverage"], items=built["items"], metrics=built["metrics"],
        status="draft", created_by=actor,
    ))
    record(conn, actor, "shift_board_created", board_id)
    return read_board(conn, board_id)


def read_board(conn, board_id):
    row = conn.execute(
        select(shift_boards).where(shift_boards.c.id == board_id)
    ).mappings().one_or_none()
    if row is None:
        return None
    board = dict(row)
    review = conn.execute(
        select(board_reviews).where(board_reviews.c.board_id == board_id)
    ).mappings().one_or_none()
    board["review"] = dict(review) if review is not None else None
    return board


def list_boards(conn, limit=30, offset=0):
    query = (select(*(shift_boards.c[key] for key in LIST_PUBLIC))
             .order_by(shift_boards.c.created_at.desc(), shift_boards.c.id)
             .limit(limit).offset(offset))
    return [dict(row) for row in conn.execute(query).mappings()]


def decide_board(conn, board_id, actor, decision, note):
    query = insert(board_reviews).values(
        board_id=board_id, reviewer=actor, decision=decision, note=note,
    )
    saved = conn.execute(
        query.on_conflict_do_nothing(index_elements=[board_reviews.c.board_id])
        .returning(board_reviews)
    ).mappings().one_or_none()
    if saved is None:
        return None
    conn.execute(shift_boards.update().where(shift_boards.c.id == board_id)
                 .values(status=decision))
    record(conn, actor, f"shift_board_{decision}", board_id)
    return dict(saved)


def read_board_review(conn, board_id):
    row = conn.execute(
        select(board_reviews).where(board_reviews.c.board_id == board_id)
    ).mappings().one_or_none()
    return dict(row) if row is not None else None
