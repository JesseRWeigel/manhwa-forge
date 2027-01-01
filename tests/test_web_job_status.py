"""Durable localhost job metadata; no real provider or listener."""
import sqlite3
import subprocess
import sys
import threading

from manhwa_forge import web


def test_pending_job_becomes_interrupted_in_new_server(tmp_path):
    started = threading.Event()
    worker_starts = []

    def idle(job, out_root):
        worker_starts.append(job.id)
        started.set()

    first = web.create_app(tmp_path)
    first.config["RUN_JOB"] = idle
    client = first.test_client()
    job_id = client.post("/api/generate", json={"idea": "local sensitive prompt"}).get_json()["job_id"]
    assert started.wait(1)
    url = f"/api/jobs/{job_id}"
    assert client.get(url).get_json() == {"job_id": job_id, "status": "pending"}

    # A fresh application instance approximates the documented single-server restart.
    # No previous application object or in-memory registry is used to read status.
    restored = web.create_app(tmp_path)
    restored.config["RUN_JOB"] = idle
    assert restored.test_client().get(url).get_json() == {"job_id": job_id, "status": "interrupted"}
    assert worker_starts == [job_id]


def test_running_and_terminal_metadata_across_instances(tmp_path):
    started = threading.Event()
    finish = threading.Event()
    closed = threading.Event()

    def fake_worker(job, root):
        job.set_status("running")
        started.set()
        assert finish.wait(2)
        folder = root / job.id
        folder.mkdir()
        (folder / "chapter.png").write_bytes(b"synthetic chapter")
        job.set_status("done")
        closed.set()

    app = web.create_app(tmp_path)
    app.config["RUN_JOB"] = fake_worker
    client = app.test_client()
    job = client.post("/api/generate", json={"idea": "not indexed", "style": "private style"})
    assert job.status_code == 200
    job_id = job.get_json()["job_id"]
    url = f"/api/jobs/{job_id}"
    try:
        assert started.wait(1)
        assert client.get(url).get_json()["status"] == "running"
        restored = web.create_app(tmp_path)
        assert restored.test_client().get(url).get_json()["status"] == "interrupted"
        assert restored.test_client().get(f"/api/stream/{job_id}").status_code == 404
    finally:
        finish.set()
    assert closed.wait(1)
    restarted = web.create_app(tmp_path).test_client()
    response = restarted.get(url)
    assert response.get_json() == {"job_id": job_id, "status": "done"}
    assert response.headers["Cache-Control"] == "no-store"
    with sqlite3.connect(tmp_path / ".web-job-status.sqlite3") as db:
        assert [column[1] for column in db.execute("PRAGMA table_info(jobs)")] == [
            "id", "instance", "status"
        ]


def test_real_worker_path_failure_persists_error_without_provider(tmp_path, monkeypatch):
    started = threading.Event()
    providers_called = []

    def worker(job, root):
        (root / job.id).touch()  # A file cannot also be a generation directory.
        web._run_job(job, root)
        started.set()

    monkeypatch.setattr(web, "ErnieClient", lambda: providers_called.append(True))
    app = web.create_app(tmp_path)
    app.config["RUN_JOB"] = worker
    client = app.test_client()
    new_job = client.post("/api/generate", json={"idea": "fake"})
    assert started.wait(1)
    job_id = new_job.get_json()["job_id"]
    assert not providers_called
    assert b"event: error" in client.get(f"/api/stream/{job_id}").data
    restored = web.create_app(tmp_path).test_client()
    assert restored.get(f"/api/jobs/{job_id}").get_json()["status"] == "error"


def test_reservation_error_launches_no_worker(tmp_path, monkeypatch):
    app = web.create_app(tmp_path)
    starts = []

    def no_record(*args):
        raise sqlite3.OperationalError("synthetic locked database")

    monkeypatch.setattr(web.JobStatusStore, "reserve", no_record)
    app.config["RUN_JOB"] = lambda *args: starts.append(True)
    response = app.test_client().post("/api/generate", json={"idea": "fake"})
    assert response.status_code == 503
    assert not starts
    assert not app.extensions["manhwa_jobs"]


def test_worker_launch_failure_keeps_error_metadata(tmp_path, monkeypatch):
    def reject(self):
        raise RuntimeError("synthetic start failure")

    app = web.create_app(tmp_path)
    monkeypatch.setattr(web.threading.Thread, "start", reject)
    client = app.test_client()
    response = client.post("/api/generate", json={"idea": "fake"})
    assert response.status_code == 503
    job_id = response.get_json()["job_id"]
    assert client.get(f"/api/jobs/{job_id}").get_json()["status"] == "error"
    assert not app.extensions["manhwa_jobs"]


def test_job_status_unknown_and_artifact_still_serves(tmp_path):
    app = web.create_app(tmp_path)
    client = app.test_client()
    job_id = "a1b2c3d4e5f6"
    folder = tmp_path / job_id
    folder.mkdir()
    (folder / "chapter.png").write_bytes(b"offline artifact")
    assert client.get(f"/api/jobs/{job_id}").status_code == 404
    assert client.get("/api/jobs/not-a-job-id").status_code == 404
    assert client.get(f"/api/image/{job_id}/chapter.png").data == b"offline artifact"


def test_abrupt_worker_process_exit_keeps_interrupted_status(tmp_path):
    child = """
import os
import sys
import threading
from pathlib import Path
from manhwa_forge.web import create_app

started = threading.Event()
alive = threading.Event()
app = create_app(Path(sys.argv[1]))

def worker(job, root):
    job.set_status("running")
    started.set()
    alive.wait()

app.config["RUN_JOB"] = worker
result = app.test_client().post("/api/generate", json={"idea": "offline"})
assert started.wait(2)
print(result.get_json()["job_id"], flush=True)
os._exit(0)
"""
    result = subprocess.run(
        [sys.executable, "-c", child, str(tmp_path)],
        check=True,
        capture_output=True,
        text=True,
        timeout=8,
    )
    job_id = result.stdout.strip()
    assert web.valid_job_id(job_id)
    client = web.create_app(tmp_path).test_client()
    assert client.get(f"/api/jobs/{job_id}").get_json()["status"] == "interrupted"
    assert client.get(f"/api/stream/{job_id}").status_code == 404


def test_generation_rejects_invalid_json_before_launch(tmp_path):
    app = web.create_app(tmp_path)
    starts = []
    app.config["RUN_JOB"] = lambda *args: starts.append(True)
    client = app.test_client()
    for payload, field in [
        (["not an object"], "JSON object"),
        ({"idea": ["not a string"]}, "idea"),
        ({"idea": "valid idea", "style": 5}, "style"),
        ({"idea": "valid idea", "panels": 8.5}, "panels"),
        ({"idea": "valid idea", "panels": True}, "panels"),
    ]:
        result = client.post("/api/generate", json=payload)
        assert result.status_code == 400, payload
        assert field in result.get_json()["error"]
    assert not starts
    assert not app.extensions["manhwa_jobs"]


def test_generation_still_accepts_form_values(tmp_path):
    app = web.create_app(tmp_path)
    started = threading.Event()
    received = []

    def fake_worker(job, root):
        received.append((job.idea, job.n_panels, job.style_hint))
        started.set()

    app.config["RUN_JOB"] = fake_worker
    result = app.test_client().post(
        "/api/generate", data={"idea": " test idea ", "panels": "8", "style": " ink "}
    )
    assert result.status_code == 200
    assert started.wait(1)
    assert received == [("test idea", 8, "ink")]


def test_busy_server_rejects_without_reserving_or_launching(tmp_path):
    started = threading.Event()
    done = threading.Event()
    workers = []

    def fake_worker(job, root):
        workers.append(threading.current_thread())
        job.set_status("running")
        started.set()
        assert done.wait(3)
        job.set_status("done")

    app = web.create_app(tmp_path)
    app.config["RUN_JOB"] = fake_worker
    first = app.test_client()
    second = app.test_client()
    assert first.post("/api/generate", json={"idea": "first"}).status_code == 200
    try:
        assert started.wait(1)
        assert second.post("/api/generate", json=[]).status_code == 400
        rejected = second.post("/api/generate", json={"idea": "second"})
        assert rejected.status_code == 429
        assert "render" in rejected.get_json()["error"]
        with sqlite3.connect(tmp_path / ".web-job-status.sqlite3") as db:
            assert db.execute("SELECT count(*) FROM jobs").fetchone() == (1,)
    finally:
        done.set()
        for worker in list(workers):
            worker.join(2)
    assert len(workers) == 1
    retried = threading.Event()
    app.config["RUN_JOB"] = lambda *args: retried.set()
    assert second.post("/api/generate", json={"idea": "retry"}).status_code == 200
    assert retried.wait(1)


def test_launch_failure_releases_render_slot(tmp_path, monkeypatch):
    app = web.create_app(tmp_path)
    client = app.test_client()

    def reject(self):
        raise RuntimeError("synthetic start failure")

    with monkeypatch.context() as ctx:
        ctx.setattr(web.threading.Thread, "start", reject)
        assert client.post("/api/generate", json={"idea": "first"}).status_code == 503

    started = threading.Event()
    app.config["RUN_JOB"] = lambda *args: started.set()
    assert client.post("/api/generate", json={"idea": "retry"}).status_code == 200
    assert started.wait(1)

def test_recent_progress_is_bounded_without_losing_finished_chapters(tmp_path, monkeypatch):
    class InlineWorker:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

    def finish(job, root):
        job.set_status("running")
        folder = root / job.id
        folder.mkdir()
        (folder / "chapter.png").write_bytes(b"synthetic chapter")
        job.set_status("done")
        job.events.publish("done", {"status": "done"})
        job.events.finish()

    monkeypatch.setattr(web, "_RETAINED_COMPLETED_JOBS", 2, raising=False)
    monkeypatch.setattr(web.threading, "Thread", InlineWorker)
    app = web.create_app(tmp_path)
    app.config["RUN_JOB"] = finish
    client = app.test_client()
    ids = []
    for _ in range(4):
        result = client.post("/api/generate", json={"idea": "synthetic only"})
        assert result.status_code == 200
        ids.append(result.get_json()["job_id"])

    assert list(app.extensions["manhwa_jobs"]) == ids[-2:]
    assert client.get(f"/api/stream/{ids[0]}").status_code == 404
    assert client.get(f"/api/jobs/{ids[0]}").get_json()["status"] == "done"
    assert client.get(f"/api/image/{ids[0]}/chapter.png").data == b"synthetic chapter"
    assert b"event: done" in client.get(f"/api/stream/{ids[-1]}").data


def test_completed_status_reports_missing_chapter_without_erasing_completion(tmp_path, monkeypatch):
    class InlineWorker:
        def __init__(self, *, target, **kwargs):
            self.target = target

        def start(self):
            self.target()

    def finish(job, root):
        job.set_status("running")
        folder = root / job.id
        folder.mkdir()
        (folder / "chapter.png").write_bytes(b"synthetic chapter")
        job.set_status("done")

    monkeypatch.setattr(web.threading, "Thread", InlineWorker)
    app = web.create_app(tmp_path)
    app.config["RUN_JOB"] = finish
    result = app.test_client().post("/api/generate", json={"idea": "fake"})
    job_id = result.get_json()["job_id"]
    path = tmp_path / job_id / "chapter.png"
    moved = tmp_path / job_id / "archived.png"
    client = web.create_app(tmp_path).test_client()
    status = f"/api/jobs/{job_id}"
    image = f"/api/image/{job_id}/chapter.png"

    assert client.get(status).get_json()["status"] == "done"
    assert client.get(image).data == b"synthetic chapter"
    path.rename(moved)
    assert client.get(image).status_code == 404
    response = client.get(status)
    assert response.get_json() == {"job_id": job_id, "status": "output_missing"}
    assert response.headers["Cache-Control"] == "no-store"
    # A redirected chapter is not a usable output, even if the target exists.
    try:
        path.symlink_to(moved)
    except (OSError, NotImplementedError):
        pass  # Symlink creation may require additional privileges on Windows.
    else:
        assert client.get(image).status_code == 404
        assert client.get(status).get_json()["status"] == "output_missing"
        path.unlink()
    moved.rename(path)
    assert client.get(status).get_json()["status"] == "done"
    assert client.get(image).data == b"synthetic chapter"

def test_client_job_id_allows_recovery_if_start_response_is_lost(tmp_path):
    started = threading.Event()
    received = []
    def worker(job, root):
        received.append(job.id)
        job.set_status("running")
        started.set()

    app = web.create_app(tmp_path)
    app.config["RUN_JOB"] = worker
    client = app.test_client()
    known = "123456abcdef"
    client.post("/api/generate", json={"idea": "synthetic", "job_id": known})
    assert started.wait(1)
    assert client.get(f"/api/jobs/{known}").get_json() == {"job_id": known, "status": "running"}
    assert received == [known]
    assert client.post("/api/generate", json={"idea": "duplicate", "job_id": known}).status_code == 409
    assert received == [known]


def test_client_job_id_validation_precedes_worker_reservation(tmp_path):
    app = web.create_app(tmp_path)
    starts = []
    app.config["RUN_JOB"] = lambda *args: starts.append(True)
    client = app.test_client()
    for bad in ("../chapter", [], True, ""):
        assert client.post("/api/generate", json={"idea": "synthetic", "job_id": bad}).status_code == 400
    assert not starts


def test_client_job_id_does_not_overwrite_unindexed_output(tmp_path):
    known = "123456abcdef"
    folder = tmp_path / known
    folder.mkdir()
    (folder / "chapter.png").write_bytes(b"old chapter")
    app = web.create_app(tmp_path)
    starts = []
    app.config["RUN_JOB"] = lambda *args: starts.append(True)
    client = app.test_client()
    assert client.post("/api/generate", json={"idea": "synthetic", "job_id": known}).status_code == 409
    assert not starts
    assert (folder / "chapter.png").read_bytes() == b"old chapter"


def test_server_generated_job_id_cannot_claim_unindexed_output(tmp_path, monkeypatch):
    from types import SimpleNamespace

    app = web.create_app(tmp_path)
    known = "123456abcdef"
    folder = tmp_path / known
    folder.mkdir()
    (folder / "chapter.png").write_bytes(b"old chapter")
    monkeypatch.setattr(web.uuid, "uuid4", lambda: SimpleNamespace(hex=known + "0" * 20))
    starts = []
    app.config["RUN_JOB"] = lambda *args: starts.append(True)

    response = app.test_client().post("/api/generate", json={"idea": "new chapter"})
    assert response.status_code == 409
    assert not starts
    with sqlite3.connect(tmp_path / ".web-job-status.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
    assert (folder / "chapter.png").read_bytes() == b"old chapter"


def test_worker_refuses_directory_created_after_reservation(tmp_path, monkeypatch):
    app = web.create_app(tmp_path)
    started = threading.Event()
    known = "fedcba654321"
    providers = []
    from types import SimpleNamespace

    def renderer():
        providers.append(True)
        return SimpleNamespace(generate_to_file=lambda path, **kwargs: path.write_bytes(b"new panel"))

    script = SimpleNamespace(
        title="New chapter", synopsis="Synthetic", style="ink",
        panels=[SimpleNamespace(idx=0, framing="wide", dialogue=None, caption=None)],
        model_dump_json=lambda **kwargs: "{}",
    )
    monkeypatch.setattr(web, "ErnieClient", renderer)
    monkeypatch.setattr(web, "wait_for_server", lambda *args, **kwargs: True)
    monkeypatch.setattr(web, "generate_script", lambda *args: script)
    monkeypatch.setattr(web, "build_panel_prompt", lambda *args: "synthetic")
    monkeypatch.setattr(web, "compose_webtoon", lambda panels, path, **kwargs: path.write_bytes(b"new chapter"))

    def worker(job, root):
        # A folder restored while the start request was being processed.
        folder = root / job.id
        folder.mkdir()
        (folder / "chapter.png").write_bytes(b"restored chapter")
        web._run_job(job, root)
        started.set()

    app.config["RUN_JOB"] = worker
    client = app.test_client()
    response = client.post("/api/generate", json={"idea": "new chapter", "job_id": known})
    assert response.status_code == 200
    assert started.wait(1)
    assert providers == []
    assert client.get(f"/api/jobs/{known}").get_json()["status"] == "error"
    assert b"event: error" in client.get(f"/api/stream/{known}").data
    folder = tmp_path / known
    assert (folder / "chapter.png").read_bytes() == b"restored chapter"
    assert list(folder.iterdir()) == [folder / "chapter.png"]
