from starlette.testclient import TestClient

from src.web import app as app_module


def test_vps_password_login_stays_on_the_selected_instance(monkeypatch):
    monkeypatch.setenv("TDM_INSTANCE_N", "2")
    monkeypatch.setattr(app_module, "_is_setup_done", lambda: True)
    monkeypatch.setattr(app_module, "_get_password", lambda: "dashboard-secret")
    app_module._LOGIN_ATTEMPTS.clear()

    client = TestClient(app_module.app)
    login_page = client.get("/", follow_redirects=False)
    assert login_page.status_code == 401
    assert 'action="/acc2/__auth_login"' in login_page.text
    assert 'href="/acc2/favicon.ico"' in login_page.text

    response = client.post(
        "/__auth_login",
        data={"password": "dashboard-secret"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/acc2/?acc=2"
    assert "Path=/acc2" in response.headers["set-cookie"]


def test_vps_setup_form_uses_the_instance_proxy_prefix(monkeypatch):
    monkeypatch.setenv("TDM_INSTANCE_N", "2")

    assert 'action="/acc2/__setup_post"' in app_module._setup_html()


def test_vps_middleware_accepts_prefixed_paths_when_used_directly(monkeypatch):
    monkeypatch.setenv("TDM_INSTANCE_N", "2")
    monkeypatch.setattr(app_module, "_is_setup_done", lambda: True)
    monkeypatch.setattr(app_module, "_get_password", lambda: "dashboard-secret")
    app_module._LOGIN_ATTEMPTS.clear()

    client = TestClient(app_module.socket_app)
    response = client.post(
        "/acc2/__auth_login",
        data={"password": "dashboard-secret"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/acc2/?acc=2"
    assert "Path=/acc2" in response.headers["set-cookie"]


def test_vps_socketio_accepts_prefixed_polling_path(monkeypatch):
    monkeypatch.setenv("TDM_INSTANCE_N", "2")

    client = TestClient(app_module.socket_app)
    response = client.get(
        "/acc2/socket.io/?EIO=4&transport=polling&t=instance-path-test"
    )

    assert response.status_code == 200
    assert response.text.startswith("0")
