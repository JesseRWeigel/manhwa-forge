"""Minimal Flask + SSE web UI for manhwa-forge.

LOCALHOST ONLY. No auth, no rate limiting, no sandboxing beyond Flask
defaults. Requests must target a loopback host; browser generation
requests must be same-origin. Do not expose this server to the internet.
The `web` CLI command deliberately defaults to 127.0.0.1.

Design:
  * One threading.Thread per job runs a tiny inline copy of the pipeline
    (script -> per-panel -> compose) so we can emit SSE events between
    steps without touching pipeline.py.
  * Each job keeps a bounded, replayable event log; SSE readers do not drain it.
  * Live jobs and SSE history are in memory; job status is indexed on disk.
"""
from __future__ import annotations

import ipaddress
import json
import re
import sqlite3
import threading
import traceback
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, render_template, request, send_from_directory
from werkzeug.exceptions import RequestEntityTooLarge

from .job_status import JobStatusStore, valid_job_id
from .layout import compose_webtoon
from .prompts import build_panel_prompt, size_for_framing
from .render import ErnieClient, wait_for_server
from .story import generate_script

# The current UI targets up to 60 panels (plus two for story pacing),
# with one script event and one terminal event.
_PROGRESS_CAPACITY = 64
_RETAINED_COMPLETED_JOBS = 16
_HEARTBEAT_SECONDS = 15.0
# Generation accepts a short textual idea and style, never media uploads.
_MAX_REQUEST_BYTES = 64 * 1024


class CursorExpired(ValueError):
    """The reader fell behind the retained event window."""


class ProgressLog:
    """Bounded per-job in-memory history with independent reader cursors."""

    def __init__(self, capacity: int = _PROGRESS_CAPACITY):
        if capacity < 1:
            raise ValueError("progress capacity must be positive")
        self._entries: deque[tuple[int, str, str]] = deque(maxlen=capacity)
        self._condition = threading.Condition()
        self._last_id = 0
        self._finished = False

    def publish(self, name: str, payload: Any) -> None:
        encoded = json.dumps(payload)
        with self._condition:
            self._last_id += 1
            self._entries.append((self._last_id, name, encoded))
            self._condition.notify_all()

    def finish(self) -> None:
        with self._condition:
            self._finished = True
            self._condition.notify_all()

    def should_stop(self, cursor: int) -> bool:
        with self._condition:
            if cursor > self._last_id:
                raise ValueError("Last-Event-ID is ahead of job progress")
            self._check_window(cursor)
            return self._finished and cursor == self._last_id

    def _check_window(self, cursor: int) -> None:
        if self._entries and cursor < self._entries[0][0] - 1:
            raise CursorExpired("Progress history expired; the existing job may still be running.")

    def after(self, cursor: int, timeout: float) -> tuple[tuple[int, str, str] | None, bool]:
        with self._condition:
            self._condition.wait_for(
                lambda: cursor < self._last_id or self._finished, timeout=timeout
            )
            self._check_window(cursor)
            if cursor < self._last_id:
                return self._entries[cursor + 1 - self._entries[0][0]], False
            return None, self._finished


@dataclass
class Job:
    """One generation job. Mutated by worker thread, read by SSE view."""
    id: str
    idea: str
    n_panels: int
    style_hint: str | None
    status: str = "pending"  # pending | running | done | error
    script: Any = None
    panel_paths: list[Path] = field(default_factory=list)
    final_chapter_path: Path | None = None
    error: str | None = None
    events: ProgressLog = field(default_factory=ProgressLog)
    record_status: Callable[[str], None] | None = field(default=None, repr=False)

    def set_status(self, status: str) -> None:
        if self.record_status is not None:
            self.record_status(status)
        self.status = status


def _sse(event: str, encoded: str, *, event_id: int | None = None) -> str:
    prefix = f"id: {event_id}\n" if event_id is not None else ""
    return f"{prefix}event: {event}\ndata: {encoded}\n\n"


def _run_job(job: Job, out_root: Path) -> None:
    """Worker body. Any exception becomes an 'error' SSE event, never crashes."""
    job_dir = out_root / job.id
    panels_dir = job_dir / "panels"
    try:
        # The directory itself must be new. An earlier existence check cannot
        # protect a chapter restored between reservation and worker startup.
        job_dir.mkdir(exist_ok=False)
        panels_dir.mkdir()
        job.set_status("running")
        ernie = ErnieClient()
        if not wait_for_server(ernie, timeout_s=10):
            raise RuntimeError(f"ERNIE server not reachable at {ernie.host}.")

        # Phase 1 — script (slow LLM call).
        script = generate_script(job.idea, job.n_panels, job.style_hint)
        job.script = script
        (job_dir / "script.json").write_text(script.model_dump_json(indent=2), encoding="utf-8")
        job.events.publish("script", {
            "title": script.title, "synopsis": script.synopsis,
            "style": script.style, "n_panels": len(script.panels),
        })

        # Phase 2 — per-panel render, one SSE event each.
        for beat in script.panels:
            h, w = size_for_framing(beat.framing)
            prompt = build_panel_prompt(beat, script)
            path = panels_dir / f"panel_{beat.idx:02d}.png"
            ernie.generate_to_file(path, prompt=prompt, height=h, width=w, seed=42 + beat.idx)
            (panels_dir / f"panel_{beat.idx:02d}.prompt.txt").write_text(prompt, encoding="utf-8")
            job.panel_paths.append(path)
            job.events.publish("panel", {
                "idx": beat.idx, "total": len(script.panels),
                "url": f"/api/image/{job.id}/panels/panel_{beat.idx:02d}.png",
                "framing": beat.framing, "dialogue": beat.dialogue, "caption": beat.caption,
            })

        # Phase 3 — composite tall chapter PNG.
        final_path = job_dir / "chapter.png"
        compose_webtoon(job.panel_paths, final_path, title=script.title)
        job.final_chapter_path = final_path
        job.set_status("done")
        job.events.publish("done", {"url": f"/api/image/{job.id}/chapter.png", "title": script.title})
    except Exception as e:
        job.error = f"{type(e).__name__}: {e}"
        traceback.print_exc()
        try:
            job.set_status("error")
        except sqlite3.Error:
            # The worker failed but an unhealthy database may still show running.
            # Never broadcast a successful terminal event in that case.
            traceback.print_exc()
            job.status = "error"
        job.events.publish("error", {"message": job.error})
    finally:
        job.events.finish()


def _loopback_host(host: str) -> bool:
    """Validate the Host authority, without resolving any DNS names."""
    try:
        authority = urlsplit(f"//{host}")
        # Accessing port checks its syntax and range.
        _ = authority.port
        hostname = authority.hostname
        if (authority.netloc != host or authority.path or authority.query
                or authority.fragment or authority.username is not None
                or authority.password is not None or not hostname):
            return False
        if hostname.lower() in ("localhost", "localhost."):
            return True
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _available_image(root: Path, job_id: str, filename: str) -> bool:
    """Recognize only real generated image paths, not redirects or other artifacts."""
    if filename != "chapter.png" and not re.fullmatch(r"panels/panel_[0-9]{2,}\.png", filename):
        return False
    image = root / job_id / filename
    try:
        # The root is already resolved. Require the expected path itself, so
        # symlinks on the job directory, panels directory or image are rejected.
        return image.resolve(strict=True) == image and image.is_file()
    except (FileNotFoundError, NotADirectoryError, RuntimeError):
        return False


def create_app(out_root: Path | None = None) -> Flask:
    """Flask app factory. `out_root` defaults to ./outputs/web."""
    app = Flask(__name__, template_folder="templates")
    app.config["MAX_CONTENT_LENGTH"] = _MAX_REQUEST_BYTES
    app.config["OUT_ROOT"] = Path(out_root) if out_root else Path("outputs/web")
    root = app.config["OUT_ROOT"].resolve()
    root.mkdir(parents=True, exist_ok=True)
    status_store = JobStatusStore(root / ".web-job-status.sqlite3", uuid.uuid4().hex)
    jobs: dict[str, Job] = {}
    app.extensions["manhwa_jobs"] = jobs
    jobs_lock = threading.Lock()
    render_slot = threading.BoundedSemaphore(1)
    # Tests monkey-patch RUN_JOB to skip ERNIE/LLM calls.
    app.config["RUN_JOB"] = _run_job

    @app.before_request
    def enforce_local_boundary():
        # A loopback bind alone does not prevent a browser from reaching this
        # server through a DNS name whose address changes to loopback.
        if not _loopback_host(request.host):
            return jsonify(error="This local server requires a loopback Host"), 403

        # HTML forms can submit cross-origin without a CORS preflight. Reject
        # browser origin/fetch metadata that disagrees with this exact origin,
        # before parsing or reserving a generation job. Local non-browser API
        # clients may omit these headers.
        if request.endpoint == "api_generate" and request.method == "POST":
            origin = request.headers.get("Origin")
            fetch_site = request.headers.get("Sec-Fetch-Site")
            if ((origin is not None and origin != request.host_url.rstrip("/"))
                    or (fetch_site is not None and fetch_site != "same-origin")):
                return jsonify(error="Generation requests must be same-origin"), 403

    @app.errorhandler(RequestEntityTooLarge)
    def request_too_large(_error):
        return jsonify(error="Generation request must be at most 64 KiB"), 413

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.post("/api/generate")
    def api_generate():
        if request.is_json:
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                return jsonify(error="generation request must be a JSON object"), 400
        else:
            data = request.form

        idea = data.get("idea")
        if not isinstance(idea, str) or not idea.strip():
            return jsonify(error="idea is required and must be text"), 400
        idea = idea.strip()

        style = data.get("style")
        if style is not None and not isinstance(style, str):
            return jsonify(error="style must be text"), 400
        style_hint = (style or "").strip() or None

        panel_value = data.get("panels")
        if panel_value is not None and type(panel_value) not in (int, str):
            return jsonify(error="panels must be an integer"), 400
        try:
            n_panels = int(panel_value or 30)
        except ValueError:
            return jsonify(error="panels must be an integer"), 400
        n_panels = max(6, min(60, n_panels))

        requested_id = data.get("job_id")
        if requested_id is not None:
            if not isinstance(requested_id, str) or not valid_job_id(requested_id):
                return jsonify(error="job_id must be a 12-character lowercase hexadecimal ID"), 400
        # Guard server-generated IDs too: a restored output may not have a
        # durable index record, or the index may already contain the ID.
        job_id = requested_id or uuid.uuid4().hex[:12]
        try:
            if (status_store.read(job_id) is not None
                    or (root / job_id).exists()
                    or (root / job_id).is_symlink()):
                return jsonify(error="Job ID already exists", job_id=job_id), 409
        except (sqlite3.Error, OSError):
            return jsonify(error="Job ID could not be checked; no worker was started"), 503

        if not render_slot.acquire(blocking=False):
            return jsonify(error="A render is already running. Try again when it finishes."), 429

        launched = False
        try:
            job = Job(id=job_id, idea=idea, n_panels=n_panels, style_hint=style_hint)
            try:
                status_store.reserve(job.id)
            except sqlite3.Error:
                app.logger.exception("Could not durably record job before launching")
                return jsonify(error="Job could not be recorded; no worker was started"), 503
            job.record_status = lambda status: status_store.transition(job.id, status)
            with jobs_lock:
                jobs[job.id] = job

            run_job = app.config["RUN_JOB"]

            def render():
                try:
                    run_job(job, root)
                finally:
                    # The slot still excludes another active worker here.
                    # Existing streams hold their own reference to the job.
                    with jobs_lock:
                        while len(jobs) > _RETAINED_COMPLETED_JOBS:
                            del jobs[next(iter(jobs))]
                    render_slot.release()

            try:
                worker = threading.Thread(
                    target=render, daemon=True, name=f"manhwa-job-{job.id}",
                )
                worker.start()
                launched = True
            except RuntimeError:
                with jobs_lock:
                    jobs.pop(job.id, None)
                try:
                    job.set_status("error")
                except sqlite3.Error:
                    app.logger.exception("Could not record failure to start job")
                return jsonify(error="Job worker could not start", job_id=job.id), 503
            return jsonify(job_id=job.id)
        finally:
            if not launched:
                render_slot.release()

    @app.get("/api/jobs/<job_id>")
    def api_job_status(job_id: str):
        if not valid_job_id(job_id):
            return jsonify(error="unknown job_id"), 404
        try:
            status = status_store.read(job_id)
        except sqlite3.Error:
            app.logger.exception("Could not read durable job status")
            return jsonify(error="Job status unavailable"), 503
        if status is None:
            return jsonify(error="unknown job_id"), 404
        # A completed record can outlive its chapter if the outputs folder
        # is cleaned up or moved. Report availability without rewriting history.
        if status == "done":
            try:
                if not _available_image(root, job_id, "chapter.png"):
                    status = "output_missing"
            except OSError:
                app.logger.exception("Could not check completed chapter availability")
                return jsonify(error="Job status unavailable"), 503
        response = jsonify(job_id=job_id, status=status)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/stream/<job_id>")
    def api_stream(job_id: str):
        with jobs_lock:
            job = jobs.get(job_id)
        if job is None:
            return jsonify(error="unknown job_id"), 404

        raw_cursor = request.headers.get("Last-Event-ID") or "0"
        if len(raw_cursor) > 20 or not (raw_cursor.isascii() and raw_cursor.isdecimal()):
            return jsonify(error="Last-Event-ID must be a non-negative integer"), 400
        start = int(raw_cursor)
        try:
            if job.events.should_stop(start):
                # EventSource treats 204 as an instruction not to reconnect.
                return Response(status=204)
        except CursorExpired as exc:
            return jsonify(error=str(exc)), 409
        except ValueError as exc:
            return jsonify(error=str(exc)), 400

        def stream():
            cursor = start
            while True:
                try:
                    item, finished = job.events.after(cursor, _HEARTBEAT_SECONDS)
                except CursorExpired as exc:
                    yield _sse("progress-expired", json.dumps({"message": str(exc)}))
                    return
                if item is None:
                    if finished:
                        return
                    yield ": keepalive\n\n"
                    continue
                cursor, name, payload = item
                yield _sse(name, payload, event_id=cursor)

        return Response(stream(), mimetype="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable nginx buffering if ever proxied
        })

    @app.get("/api/image/<job_id>/<path:filename>")
    def api_image(job_id: str, filename: str):
        # Validate the directory component separately from Flask's filename checks.
        # The status index stays outside any per-job serving directory.
        if not valid_job_id(job_id):
            return jsonify(error="unknown job_id"), 404
        try:
            available = _available_image(root, job_id, filename)
        except OSError:
            app.logger.exception("Could not check image availability")
            return jsonify(error="Image unavailable"), 503
        if not available:
            return jsonify(error="unknown image"), 404
        response = send_from_directory(root / job_id, filename, mimetype="image/png")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    return app


def main() -> None:
    """Entry point for `python -m manhwa_forge.web`."""
    create_app().run(host="127.0.0.1", port=5001, debug=False, threaded=True)


if __name__ == "__main__":
    main()
