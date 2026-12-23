from importlib import import_module

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services.client_auth import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, issue_csrf_token


@pytest.fixture
def regulatory_client(monkeypatch):
    module = import_module("app.routers.regulatory_alerts")
    watchlist_calls = []
    monkeypatch.setattr(module, "get_server_watchlist", lambda config, email: watchlist_calls.append(email) or {"stocks": [{"code": "002242"}]})
    monkeypatch.setattr(module, "load_regulatory_alerts", lambda config, date, stocks, **kwargs: {"stocks": stocks})
    app = FastAPI()
    app.include_router(module.router)
    return TestClient(app), module, watchlist_calls


def test_public_query_does_not_read_personal_watchlist(regulatory_client):
    client, _, calls = regulatory_client
    response = client.get("/api/regulatory-alerts?date=20261113")
    assert response.status_code == 200
    assert response.json()["stocks"] == []
    assert calls == []


def test_personal_query_requires_existing_client_auth(regulatory_client):
    client, module, calls = regulatory_client
    path = "/api/regulatory-alerts?date=20261113&user_email=reader%40example.com"
    assert client.get(path).status_code == 403
    assert calls == []
    token = issue_csrf_token(module.CONFIG)
    client.cookies.set(CSRF_COOKIE_NAME, token)
    response = client.get(path, headers={CSRF_HEADER_NAME: token})
    assert response.status_code == 200
    assert response.json()["stocks"] == [{"code": "002242"}]
    assert calls == ["reader@example.com"]
