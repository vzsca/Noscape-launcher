from fastapi.testclient import TestClient

from noscape_core.api import create_app


class FakeRuntime:
    def ping(self):
        return True

    def list_managed(self):
        return [
            {
                "id": "abc123",
                "name": "sample-bot",
                "image": "ghcr.io/example/sample:1.0.0",
                "status": "running",
                "state": "running",
                "created": None,
            }
        ]

    def start(self, container_id):
        return {"id": container_id, "name": "sample-bot", "state": "running", "action": "start"}

    def stop(self, container_id):
        return {"id": container_id, "name": "sample-bot", "state": "exited", "action": "stop"}

    def restart(self, container_id):
        return {"id": container_id, "name": "sample-bot", "state": "running", "action": "restart"}

    def logs(self, container_id, tail=200):
        return {"id": container_id, "name": "sample-bot", "lines": ["hello"]}


def test_health_reports_core_and_docker():
    client = TestClient(create_app(lambda: FakeRuntime()))

    response = client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["docker"] == "available"


def test_list_containers_returns_managed_containers():
    client = TestClient(create_app(lambda: FakeRuntime()))

    response = client.get("/api/v1/containers")

    assert response.status_code == 200
    assert response.json()[0]["name"] == "sample-bot"


def test_container_action_route():
    client = TestClient(create_app(lambda: FakeRuntime()))

    response = client.post("/api/v1/containers/abc123/stop")

    assert response.status_code == 200
    assert response.json()["action"] == "stop"


def test_logs_tail_is_bounded():
    client = TestClient(create_app(lambda: FakeRuntime()))

    assert client.get("/api/v1/containers/abc123/logs?tail=1001").status_code == 422
