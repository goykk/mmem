"""Web API：健康检查、权限拒绝与参数校验。

接口层不复制业务逻辑，这里只验证三件事：能否连库、是否按角色拒绝、
以及时间参数是否被严格校验。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mmem.api.app import app
from mmem.db import apply_schema, wait_for_db


@pytest.fixture(scope="module")
def client():
    try:
        wait_for_db(timeout_s=5)
    except Exception:
        pytest.skip("数据库未就绪，跳过 API 测试")
    apply_schema()
    with TestClient(app) as test_client:
        yield test_client


def test_health(client):
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}


def test_report_requires_manager(client):
    denied = client.get(
        "/api/report", params={"tenant": "demo", "site": "S1", "role": "engineer"}
    )
    assert denied.status_code == 403
    assert "report" in denied.json()["detail"]

    allowed = client.get(
        "/api/report", params={"tenant": "demo", "site": "S1", "role": "manager"}
    )
    assert allowed.status_code == 200
    payload = allowed.json()
    assert payload["site"] == "S1"
    assert isinstance(payload["events"], int)


def test_search_allows_engineer(client):
    res = client.post(
        "/api/search",
        json={
            "tenant": "demo",
            "site": "S1",
            "role": "engineer",
            "asset_model": "NO-SUCH-MODEL",
            "batch": "B0",
            "fault_code": "E0000",
        },
    )
    assert res.status_code == 200
    assert isinstance(res.json()["groups"], list)


def test_ask_rejects_manager(client):
    res = client.post(
        "/api/ask",
        json={
            "tenant": "demo",
            "site": "S1",
            "role": "manager",
            "asset_model": "X-200",
            "batch": "B2024Q3",
            "fault_code": "E1042",
            "as_of": "2025-01-01T00:00:00+08:00",
        },
    )
    assert res.status_code == 403


def test_ask_rejects_naive_time(client):
    res = client.post(
        "/api/ask",
        json={
            "tenant": "demo",
            "site": "S1",
            "role": "engineer",
            "asset_model": "X-200",
            "batch": "B2024Q3",
            "fault_code": "E1042",
            "as_of": "2025-01-01T00:00:00",
        },
    )
    assert res.status_code == 400
