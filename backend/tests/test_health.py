"""Factory wiring: the app boots, serves health, and publishes its OpenAPI spec."""


def test_health_reports_dependencies_up(client):
    response = client.get("/api/health")

    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "ok"
    assert body["checks"] == {"database": True, "redis": True}


def test_openapi_spec_is_served(client):
    """This spec generates the frontend's types via `npm run gen:api`.

    If it stops being served, type generation silently produces nothing.
    """
    response = client.get("/api/openapi.json")

    assert response.status_code == 200
    spec = response.get_json()
    assert spec["info"]["title"] == "Snaplink API"
    assert spec["openapi"].startswith("3.")
    assert "/api/health" in spec["paths"]


def test_swagger_ui_is_served(client):
    assert client.get("/api/docs").status_code == 200
