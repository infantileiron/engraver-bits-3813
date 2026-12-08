from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import JSONResponse

from src.contracts import RetestSubmission
from src.regrinds import list_events
from src.retests import ingest_retests, list_batches, list_samples
from src.security import identity
from src.storage import engine

router = APIRouter(prefix="/api", tags=["retest"])


@router.post("/retests", status_code=201)
def submit_retests(
    payload: RetestSubmission,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", max_length=128),
    actor=Depends(identity),
):
    """再研工位回传复测结果。

    每条样本必须引用已签发的再研事件 ``regrind_id``；批次回执号/幂等头保证
    重试不重复计样，同一再研事件的重复样本按 duplicate 处理。
    """
    with engine.begin() as conn:
        response, replayed = ingest_retests(conn, payload, actor["email"], idempotency_key)
    if replayed:
        return JSONResponse(response, status_code=200)
    return JSONResponse(response, status_code=201)


@router.get("/retests/samples")
def get_retest_samples(
    material: str | None = Query(default=None, max_length=150),
    shift_code: str | None = Query(default=None, max_length=150),
    limit: int = Query(1000, ge=1, le=5000),
    actor=Depends(identity),
):
    with engine.connect() as conn:
        samples = list_samples(conn, material=material, shift_code=shift_code, limit=limit)
    return {"samples": samples, "count": len(samples),
            "notice": "复测为再研选择性小样本，不得当作材料全体准确率"}


@router.get("/retests/batches")
def get_retest_batches(
    limit: int = Query(30, ge=1, le=100),
    offset: int = Query(0, ge=0),
    actor=Depends(identity),
):
    with engine.connect() as conn:
        return {"batches": list_batches(conn, limit, offset)}


@router.get("/regrinds")
def get_regrinds(
    case_id: str | None = Query(default=None, max_length=150),
    shift_code: str | None = Query(default=None, max_length=150),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    actor=Depends(identity),
):
    """已签发再研事件台账：工位据此取得合法 ``regrind_id`` 后回传复测。"""
    with engine.connect() as conn:
        events = list_events(conn, case_id=case_id, shift_code=shift_code,
                            limit=limit, offset=offset)
    return {"events": events, "count": len(events)}


@router.get("/retest-policy")
def retest_policy(actor=Depends(identity)):
    from src.business.retest import (
        CHIP_BANDS, MIN_SAMPLES_PER_BAND, SAMPLE_SCOPE_NOTICE,
    )
    return {
        "rule": "再研工位只回传已签发再研事件的复测；重试幂等；同一刀尖再次再研"
                "产生独立事件与样本；晚到记录只进入之后的下一班清单。",
        "chip_bands": CHIP_BANDS,
        "min_samples_per_band": MIN_SAMPLES_PER_BAND,
        "sample_scope_notice": SAMPLE_SCOPE_NOTICE,
    }
