"""Browser request isolation for the documented localhost-only UI."""
import sqlite3

import pytest

from manhwa_forge import web


@pytest.fixture
def offline_app(tmp_path, monkeypatch):
    # Exercise the actual route/reservation path without any renderer or LLM.
    class InlineWorker:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

    started = []
    monkeypatch.setattr(web.threading, "Thread", InlineWorker)
    app = web.create_app(tmp_path)
    app.config["RUN_JOB"] = lambda job, root: started.append(job.id)
    return app, started, tmp_path / ".web-job-status.sqlite3"


@pytest.mark.parametrize("headers", [
    {"Origin": "https://example.invalid"},
    {"Origin": "null"},
    {"Origin": "http://localhost:5002"},
    {"Origin": "http://127.0.0.1:5001"},
    {"Origin": "http://localhost:5001, https://example.invalid"},
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
])
@pytest.mark.parametrize("body_kind", ["form", "json"])
def test_cross_origin_generation_rejected_before_reservation(offline_app, headers, body_kind):
    app, started, database = offline_app
    response = app.test_client().post(
        "/api/generate", base_url="http://localhost:5001", headers=headers,
        **({"data": {"idea": "synthetic"}} if body_kind == "form" else
           {"json": {"idea": "synthetic"}}),
    )
    assert response.status_code == 403
    assert not started
    assert not app.extensions["manhwa_jobs"]
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone() == (0,)


@pytest.mark.parametrize("host", [
    "example.invalid:5001",
    "localhost.example.invalid:5001",
    "192.168.1.20:5001",
])
def test_non_loopback_host_rejected_even_with_same_origin(offline_app, host):
    app, started, database = offline_app
    client = app.test_client()
    base_url = f"http://{host}"
    assert client.get("/", base_url=base_url).status_code == 403
    response = client.post(
        "/api/generate", base_url=base_url,
        headers={"Origin": base_url, "Sec-Fetch-Site": "same-origin"},
        json={"idea": "synthetic"},
    )
    assert response.status_code == 403
    assert not started
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone() == (0,)


@pytest.mark.parametrize("base_url", [
    "http://localhost:5001",
    "http://127.0.0.1:5001",
    "http://127.0.0.2:5001",
    "http://[::1]:5001",
    "http://localhost",
])
def test_local_browser_can_generate_and_check_status(offline_app, base_url):
    app, started, _ = offline_app
    client = app.test_client()
    assert client.get("/", base_url=base_url).status_code == 200
    response = client.post(
        "/api/generate", base_url=base_url,
        json={"idea": "synthetic"},
        headers={"Origin": base_url, "Sec-Fetch-Site": "same-origin"},
    )
    assert response.status_code == 200
    job_id = response.get_json()["job_id"]
    assert started == [job_id]
    assert client.get(f"/api/jobs/{job_id}", base_url=base_url).get_json()["status"] == "pending"


def test_local_nonbrowser_integration_and_form_still_work(offline_app):
    app, started, _ = offline_app
    client = app.test_client()
    first = client.post("/api/generate", data={"idea": "synthetic form"})
    second = client.post("/api/generate", json={"idea": "synthetic JSON"})
    assert first.status_code == second.status_code == 200
    assert started == [first.get_json()["job_id"], second.get_json()["job_id"]]


@pytest.mark.parametrize("body_kind", ["json", "form", "multipart"])
def test_generation_request_size_limit_before_job_reservation(offline_app, body_kind):
    app, started, database = offline_app
    # An ordinary over-limit body is enough to exercise the actual parser.
    # The mock worker never calls a model or touches a real chapter.
    payload = {"idea": "x" * (64 * 1024)}
    kwargs = {"json": payload} if body_kind == "json" else {"data": payload}
    if body_kind == "multipart":
        kwargs["content_type"] = "multipart/form-data"
    response = app.test_client().post("/api/generate", **kwargs)
    assert response.status_code == 413
    assert response.get_json()["error"]
    assert not started
    assert not app.extensions["manhwa_jobs"]
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone() == (0,)

    # A rejected request does not occupy the only local renderer slot.
    assert app.test_client().post("/api/generate", json={"idea": "short story"}).status_code == 200
    assert len(started) == 1


def test_generation_accepts_request_below_size_limit(offline_app):
    app, started, _ = offline_app
    response = app.test_client().post("/api/generate", json={"idea": "x" * (63 * 1024)})
    assert response.status_code == 200
    assert started == [response.get_json()["job_id"]]


def test_image_route_serves_only_generated_image_paths(tmp_path):
    app = web.create_app(tmp_path)
    client = app.test_client()
    job_id = "a1b2c3d4e5f6"
    job = tmp_path / job_id
    (job / "panels").mkdir(parents=True)
    for name in ("chapter.png", "panels/panel_01.png", "script.json", "panels/panel_01.prompt.txt", "other.html"):
        (job / name).write_bytes(b"synthetic artifact")
    for name in ("script.json", "panels/panel_01.prompt.txt", "other.html"):
        assert client.get(f"/api/image/{job_id}/{name}").status_code == 404
    for name in ("chapter.png", "panels/panel_01.png"):
        response = client.get(f"/api/image/{job_id}/{name}")
        assert response.status_code == 200
        assert response.data == b"synthetic artifact"
        assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_image_route_does_not_follow_redirected_artifacts(tmp_path):
    app = web.create_app(tmp_path)
    client = app.test_client()
    job_id = "a1b2c3d4e5f6"
    job = tmp_path / job_id
    job.mkdir()
    outside = tmp_path / "unrelated"
    outside.mkdir()
    (outside / "chapter.png").write_bytes(b"synthetic unrelated artifact")
    (outside / "panel_01.png").write_bytes(b"synthetic panel")
    try:
        (job / "chapter.png").symlink_to(outside / "chapter.png")
        (job / "panels").symlink_to(outside, target_is_directory=True)
        (tmp_path / "b1b2c3d4e5f6").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks not available")
    assert client.get(f"/api/image/{job_id}/chapter.png").status_code == 404
    assert client.get(f"/api/image/{job_id}/panels/panel_01.png").status_code == 404
    assert client.get("/api/image/b1b2c3d4e5f6/chapter.png").status_code == 404
