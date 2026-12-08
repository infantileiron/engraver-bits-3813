from fastapi import APIRouter, Depends, HTTPException

from src.audit import record
from src.business.profile import PROFILE
from src.contracts import ReviewInput
from src.datasets import read_dataset
from src.exports import as_csv
from src.regrinds import event_regrind_map, issue_events
from src.reviews import decide, read_review
from src.runs_api import require_run
from src.security import identity, require_role
from src.settings import JWT_ISSUER
from src.storage import engine

router = APIRouter(prefix="/api/plans")


def plan_shift_code(conn, run):
    """从候选行 shift_lot 众数推断该清单所属班次；缺省用 run 短号。"""
    rows = read_dataset(conn, run["dataset_id"]) or []
    lots = [row["shift_lot"] for row in rows
            if row.get("cohort") == "candidate" and row.get("shift_lot")]
    if not lots:
        return f"RUN-{run['id'][:8]}"
    return max(set(lots), key=lots.count)


@router.get("/{run_id}")
def plan(run_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        run = require_run(conn, run_id, succeeded=True)
        review = read_review(conn, run_id)
    return {"run_id": run_id, "project": PROFILE["title"], "review": review,
            "items": run["result"]["items"]}


@router.post("/{run_id}/review", status_code=201)
def review_plan(run_id: str, payload: ReviewInput, actor=Depends(require_role("reviewer"))):
    with engine.begin() as conn:
        run = require_run(conn, run_id, succeeded=True)
        review = decide(conn, run_id, actor["email"], payload.decision, payload.note)
        if review is None:
            raise HTTPException(409, "The plan already has a recorded decision; submit a new run")
        if payload.decision == "approved":
            # 签发即把“本班再研”条目登记为再研事件，工位只能对这些事件回传复测。
            shift_code = plan_shift_code(conn, run)
            issue_events(
                conn, source_kind="plan", source_id=run_id, run_id=run_id,
                items=run["result"]["items"], shift_code=shift_code,
                actor=actor["email"],
            )
    return review


@router.get("/{run_id}/export")
def export_plan(run_id: str, actor=Depends(identity)):
    with engine.connect() as conn:
        run = require_run(conn, run_id, succeeded=True)
        review = read_review(conn, run_id)
    if review is None or review["decision"] != "approved":
        raise HTTPException(409, "Approval is required before handoff")
    with engine.begin() as conn:
        regrind_map = event_regrind_map(conn, source_kind="plan", source_id=run_id)
        record(conn, actor["email"], "plan_exported", run_id)
    rows = []
    for item in run["result"]["items"]:
        row = dict(item)
        if item["case_id"] in regrind_map:
            row["regrind_id"] = regrind_map[item["case_id"]]
        rows.append(row)
    return as_csv(rows, f"{JWT_ISSUER}-{run_id[:8]}.csv")
