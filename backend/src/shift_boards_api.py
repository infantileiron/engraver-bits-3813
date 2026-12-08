from fastapi import APIRouter, Depends, HTTPException, Query

from src.audit import record
from src.contracts import BoardCreate, ReviewInput
from src.exports import as_csv
from src.regrinds import event_regrind_map, issue_events
from src.runs_api import require_run
from src.security import identity, require_role
from src.settings import JWT_ISSUER
from src.shift_boards import create_board, decide_board, list_boards, read_board
from src.storage import engine

router = APIRouter(prefix="/api/shift-boards", tags=["shift-boards"])


def require_board(conn, board_id):
    board = read_board(conn, board_id)
    if board is None:
        raise HTTPException(404, "Shift board not found")
    return board


@router.post("", status_code=201)
def create_next_board(payload: BoardCreate, actor=Depends(require_role("analyst"))):
    """开班前依据成功 run 与累计复测覆盖生成下一班清单（草稿）。"""
    from src.datasets import read_dataset

    with engine.begin() as conn:
        run = require_run(conn, payload.run_id, succeeded=True)
        rows = read_dataset(conn, run["dataset_id"])
        if rows is None:
            raise HTTPException(404, "Dataset not found")
        board = create_board(
            conn, run=run, rows=rows, actor=actor["email"],
            target_shift=payload.target_shift, cutoff_at=payload.cutoff_at,
            bench_minutes=payload.bench_minutes,
        )
    return board


@router.get("")
def boards(limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0),
           actor=Depends(identity)):
    with engine.connect() as conn:
        return list_boards(conn, limit, offset)


@router.get("/{board_id}")
def board_detail(board_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        return require_board(conn, board_id)


@router.post("/{board_id}/review", status_code=201)
def review_board(board_id: str, payload: ReviewInput,
                 actor=Depends(require_role("reviewer"))):
    """班长签发（approved）或退回（returned）下一班清单；签发时为再研条目建事件。"""
    with engine.begin() as conn:
        board = require_board(conn, board_id)
        review = decide_board(conn, board_id, actor["email"], payload.decision, payload.note)
        if review is None:
            raise HTTPException(409, "The shift board already has a recorded decision; create a new board")
        if payload.decision == "approved":
            issue_events(
                conn, source_kind="board", source_id=board_id,
                run_id=board["source_run_id"], board_id=board_id,
                items=board["items"], shift_code=board["target_shift"],
                actor=actor["email"],
            )
    return review


@router.get("/{board_id}/export")
def export_board(board_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        board = require_board(conn, board_id)
    if board["review"] is None or board["review"]["decision"] != "approved":
        raise HTTPException(409, "Approval is required before handoff to the workstation")
    with engine.begin() as conn:
        regrind_map = event_regrind_map(conn, source_kind="board", source_id=board_id)
        record(conn, actor["email"], "shift_board_exported", board_id)
    rows = []
    for item in board["items"]:
        row = dict(item)
        if item["case_id"] in regrind_map:
            row["regrind_id"] = regrind_map[item["case_id"]]
        rows.append(row)
    return as_csv(rows, f"{JWT_ISSUER}-next-{board_id[:8]}.csv")
