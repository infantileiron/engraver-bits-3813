"""Pytest 基础设施：把后端目录放入 sys.path，并准备本地 Postgres/Redis。

环境变量已存在时（例如评分 harness 提供的 DATABASE_URL）不会覆盖。
默认连本机 18044 的 workbench_test 库与 Redis db1，便于离线自检。
"""

import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://studio@127.0.0.1:18044/workbench_test",
)
os.environ.setdefault("JWT_SECRET", "pytest_local_jwt_secret_at_least_32_bytes_0123456789")
os.environ.setdefault("JWT_ISSUER", "yangfan-50-engraver-bits")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/1")
os.environ.setdefault("SEED_DEMO", "false")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from src.main import app  # noqa: E402
from src.storage import engine, initialize  # noqa: E402

DEMO_PASSWORD = "Yangfan-demo-2026"
DEMO_EMAILS = {
    "analyst": "analyst@demo.local",
    "reviewer": "reviewer@demo.local",
    "viewer": "viewer@demo.local",
    "station": "station@demo.local",
}


@pytest.fixture(scope="session")
def seeded():
    """建表并播种演示账号与 demo 数据集（每轮测试会话一次）。

    仅在专用测试库（库名含 ``test``）或显式 ``VERIFY_RESET_DB=1`` 时清空
    业务表，避免误清共享库；``seed()`` 本身按唯一约束幂等。
    """
    initialize()
    db_name = engine.url.database or ""
    if "test" in db_name.lower() or os.environ.get("VERIFY_RESET_DB") == "1":
        with engine.begin() as conn:
            conn.execute(text(
                "TRUNCATE TABLE board_reviews, shift_boards, retest_samples, retest_batches, "
                "regrind_events, reviews, runs, events, accounts, datasets "
                "RESTART IDENTITY CASCADE"
            ))
    from scripts.seed_demo import seed
    info = seed()
    return info


@pytest.fixture()
def client(seeded):
    with TestClient(app) as test_client:
        yield test_client


def login(client, role):
    response = client.post(
        "/api/auth/login",
        json={"email": DEMO_EMAILS[role], "password": DEMO_PASSWORD},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


@pytest.fixture()
def headers(client):
    class HeadersFactory:
        @staticmethod
        def for_role(role):
            return login(client, role)

    return HeadersFactory()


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
