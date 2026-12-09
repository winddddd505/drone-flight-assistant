"""Static hosting tests for the drone assistant prototype page."""

from fastapi.testclient import TestClient


def _client():
    import src.api as api

    api._assistant_instance = None
    return TestClient(api.app)


def test_drone_page_and_assets_are_served():
    client = _client()
    page = client.get("/web/")
    assert page.status_code == 200
    assert "无人机飞行条件助手" in page.text
    assert "飞行判定尚未接入" in page.text
    assert client.get("/web/drone.css").status_code == 200
    assert client.get("/web/drone.js").status_code == 200


def test_removed_travel_assets_are_not_part_of_new_page():
    page = _client().get("/web/").text
    assert "app.css" not in page
    assert "mock.js" not in page


def test_root_contract_and_browser_redirect():
    client = _client()
    root = client.get("/")
    assert root.status_code == 200
    assert root.json()["web"] == "/web/"
    browser = client.get("/", headers={"Accept": "text/html"}, follow_redirects=False)
    assert browser.status_code == 307
    assert browser.headers["location"] == "/web/"
