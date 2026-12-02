from __future__ import annotations

import asyncio
import hashlib
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import web

from .pro_doctorfile import DoctorExportError, build_doctor_file
from .utils.crypto import MAGIC as DOCTOR_MAGIC, MAGIC_V1 as DOCTOR_MAGIC_V1

JOB_TTL_SECONDS = 30 * 60


@dataclass
class ExportJobState:
    job_id: str
    created_at: float
    phase: str = "pending"
    percent: int = 0
    logs: list[str] = field(default_factory=list)
    done: bool = False
    error: str | None = None
    result: dict[str, Any] | None = None
    temp_dir: Path | None = None
    doctor_path: Path | None = None
    filename: str | None = None
    current_item_name: str | None = None
    current_item_percent: int | None = None
    structure_preview: list[str] | None = None

    def log(self, message: str) -> None:
        timestamp = time.strftime("%H:%M:%S")
        entry = f"[{timestamp}] {message}"
        self.logs.append(entry)
        if len(self.logs) > 200:
            self.logs = self.logs[-200:]


EXPORT_JOBS: dict[str, ExportJobState] = {}
EXPORT_JOBS_LOCK = asyncio.Lock()


def _cleanup_jobs() -> None:
    now = time.time()
    expired = [
        job_id
        for job_id, job in EXPORT_JOBS.items()
        if now - job.created_at > JOB_TTL_SECONDS
    ]
    for job_id in expired:
        job = EXPORT_JOBS.pop(job_id, None)
        if job and job.temp_dir:
            shutil.rmtree(job.temp_dir, ignore_errors=True)


async def start_export_job(workflow: dict[str, Any], filename: str) -> ExportJobState:
    async with EXPORT_JOBS_LOCK:
        job_id = f"job-{int(time.time() * 1000)}"
        job = ExportJobState(job_id=job_id, created_at=time.time(), filename=filename)
        EXPORT_JOBS[job_id] = job

    def runner() -> None:
        try:
            total_bytes = 0
            bytes_done = 0
            current_item = {"name": None, "size": 0, "done": 0, "percent": -1}

            def update_overall() -> None:
                if total_bytes <= 0:
                    return
                progress = 5 + int((bytes_done / total_bytes) * 75)
                job.percent = max(5, min(80, progress))

            def on_structure_preview(lines: list[str], total: int) -> None:
                nonlocal total_bytes
                total_bytes = total
                job.structure_preview = lines
                job.log("Package contents:")
                for line in lines:
                    job.log(f"- {line}")
                job.phase = "files"
                job.percent = 5

            def on_file_start(name: str, size: int, kind: str) -> None:
                current_item["name"] = f"{kind}: {name}"
                current_item["size"] = size
                current_item["done"] = 0
                current_item["percent"] = -1
                job.phase = "files"
                job.current_item_name = current_item["name"]
                job.current_item_percent = 0

            def on_file_progress(name: str, percent: int, bytes_read: int) -> None:
                nonlocal bytes_done
                if percent != current_item["percent"]:
                    current_item["percent"] = percent
                    job.current_item_percent = percent
                delta = bytes_read - current_item["done"]
                if delta > 0:
                    bytes_done = min(total_bytes, bytes_done + delta)
                    current_item["done"] = bytes_read
                update_overall()

            def on_phase(phase: str, percent: int, message: str | None) -> None:
                job.phase = phase
                job.percent = percent
                if message:
                    job.log(message)

            job.phase = "prepare"
            job.percent = 0
            job.log("Starting export")
            package = build_doctor_file(
                workflow,
                on_structure_preview=on_structure_preview,
                on_file_start=on_file_start,
                on_file_progress=on_file_progress,
                on_phase=on_phase,
            )
            job.temp_dir = package.temp_dir
            job.doctor_path = package.doctor_path
            job.phase = "verify"
            job.percent = 90
            magic_ok = False
            digest = hashlib.sha256()
            with package.doctor_path.open("rb") as handle:
                head = handle.read(64)
                magic_ok = head.startswith(DOCTOR_MAGIC) or head.startswith(DOCTOR_MAGIC_V1)
                handle.seek(0)
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            if not magic_ok:
                raise RuntimeError("Export produced invalid .doctor file")
            job.result = {
                "sha256": digest.hexdigest(),
                "size": package.doctor_path.stat().st_size,
                "magic": DOCTOR_MAGIC.decode("ascii"),
            }
            job.phase = "ready"
            job.percent = 98
            job.done = True
            job.log("Package ready for download")
        except DoctorExportError as exc:
            job.error = exc.message
            job.result = exc.details
            job.done = True
            job.phase = "error"
            job.log(f"Error: {exc.message}")
        except Exception as exc:  # noqa: BLE001
            job.error = str(exc)
            job.done = True
            job.phase = "error"
            job.log(f"Error: {exc}")

    asyncio.create_task(asyncio.to_thread(runner))
    return job


def get_export_job(job_id: str) -> ExportJobState | None:
    _cleanup_jobs()
    return EXPORT_JOBS.get(job_id)


def remove_export_job(job_id: str) -> None:
    job = EXPORT_JOBS.pop(job_id, None)
    if job and job.temp_dir:
        shutil.rmtree(job.temp_dir, ignore_errors=True)


async def stream_export_file(request: web.Request, job: ExportJobState) -> web.StreamResponse:
    if not job.doctor_path or not job.doctor_path.exists():
        raise web.HTTPNotFound(text="Export file not found")
    response = web.StreamResponse(
        headers={
            "Content-Disposition": f"attachment; filename=\"{job.filename}\"",
            "Content-Type": "application/octet-stream",
            "Cache-Control": "no-store",
        }
    )
    await response.prepare(request)
    try:
        with job.doctor_path.open("rb") as handle:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                await response.write(chunk)
        await response.write_eof()
    finally:
        if job.job_id:
            remove_export_job(job.job_id)
    return response
