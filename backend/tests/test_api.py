import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ["DATABASE_URL"] = "sqlite:///./test.db"
os.environ["JWT_SECRET"] = "test-secret-that-is-at-least-32-characters"

from fastapi.testclient import TestClient

from app.main import Base, app, engine


Base.metadata.create_all(engine)


client = TestClient(app)


def test_health():
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "focusberry-api"}


def test_register_login_and_sync():
    register = client.post(
        "/api/auth/register",
        json={"email": "User@example.com", "password": "password123"},
    )
    assert register.status_code == 200
    token = register.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    me = client.get("/api/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["email"] == "user@example.com"

    sync = client.put(
        "/api/sync",
        headers=headers,
        json={"data": '{"tasks":[]}', "version": 1},
    )
    assert sync.status_code == 200
    assert sync.json()["data"] == '{"tasks":[]}'

    login = client.post(
        "/api/auth/login",
        json={"email": "USER@example.com", "password": "password123"},
    )
    assert login.status_code == 200
