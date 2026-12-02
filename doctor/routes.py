from __future__ import annotations

from pathlib import Path
import shutil
import time
import uuid

from aiohttp import web

from server import PromptServer

from .analyze import analyze_workflow
from .lockfile import build_lockfile
from .pack import build_pack
from .preflight import run_preflight
from .pro_doctorfile import DoctorExportError, build_doctor_file
from .pro_export import get_export_job, start_export_job, stream_export_file
from .pro_import import cancel_job, get_job, job_logs, plan_from_file, start_apply_job
from .lease_dev import load_dev_lease, save_dev_lease
from .utils.restart import request_restart
from .utils.runtime_paths import (
    ensure_runtime_dirs,
    ensure_staging_subdir,
    get_doctor_protected_root,
    mkdtemp_in_staging,
)

STAGED_UPLOAD_TTL_SECONDS = 30 * 60
STAGED_UPLOADS: dict[str, dict[str, object]] = {}


def _cleanup_staged_uploads() -> None:
    now = time.time()
    expired = [
        token
        for token, info in STAGED_UPLOADS.items()
        if now - float(info["created_at"]) > STAGED_UPLOAD_TTL_SECONDS
    ]
    for token in expired:
        info = STAGED_UPLOADS.pop(token, None)
        if not info:
            continue
        path = info.get("path")
        if isinstance(path, Path) and path.exists():
            shutil.rmtree(path, ignore_errors=True)


def _sanitize_filename(name: str) -> str:
    cleaned = name.strip().replace("\\", "_").replace("/", "_")
    for char in (":", "*", "?", "\"", "<", ">", "|"):
        cleaned = cleaned.replace(char, "_")
    cleaned = cleaned.strip().strip(".")
    if not cleaned:
        return "workflow.doctor"
    return cleaned[:80]


def register_routes() -> None:
    routes = PromptServer.instance.routes

    @routes.post("/doctor/analyze")
    async def doctor_analyze(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": f"Invalid JSON: {exc}"}, status=400)
        report = analyze_workflow(payload)
        return web.json_response(report)

    @routes.post("/doctor/lock")
    async def doctor_lock(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": f"Invalid JSON: {exc}"}, status=400)
        report = analyze_workflow(payload)
        lockfile = build_lockfile(payload, report)
        return web.json_response(lockfile)

    @routes.post("/doctor/pack")
    async def doctor_pack(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": f"Invalid JSON: {exc}"}, status=400)
        pack_bytes = build_pack(payload)
        headers = {
            "Content-Disposition": "attachment; filename=\"comfyui-repro-pack.zip\""
        }
        return web.Response(body=pack_bytes, headers=headers, content_type="application/zip")

    @routes.get("/doctor/preflight")
    async def doctor_preflight(_request: web.Request) -> web.Response:
        report = run_preflight()
        return web.json_response(report)

    @routes.post("/doctor/preflight")
    async def doctor_preflight_post(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": f"Invalid JSON: {exc}"}, status=400)
        report = analyze_workflow(payload)
        lockfile = build_lockfile(payload, report)
        base = run_preflight()
        base["local_checks"] = lockfile.get("local_checks", {})
        base["issues"] = lockfile.get("issues", [])
        return web.json_response(base)

    @routes.post("/doctor/pro/export/start")
    async def doctor_pro_export_start(request: web.Request) -> web.Response:
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": f"Invalid JSON: {exc}"}, status=400)
        name = request.query.get("name")
        filename = _sanitize_filename(name) if name else "workflow.doctor"
        if not filename.endswith(".doctor"):
            filename = f"{filename}.doctor"
        job = await start_export_job(payload, filename)
        return web.json_response({"ok": True, "job_id": job.job_id})

    @routes.get("/doctor/pro/export/job/{job_id}")
    async def doctor_pro_export_job(request: web.Request) -> web.Response:
        job_id = request.match_info.get("job_id")
        job = get_export_job(job_id)
        if not job:
            return web.json_response({"ok": False, "error": "Job not found"}, status=404)
        return web.json_response(
            {
                "ok": True,
                "job_id": job.job_id,
                "phase": job.phase,
                "percent": job.percent,
                "logs": job.logs,
                "done": job.done,
                "error": job.error,
                "result": job.result,
                "filename": job.filename,
                "current_item_name": job.current_item_name,
                "current_item_percent": job.current_item_percent,
                "structure_preview": job.structure_preview,
            }
        )

    @routes.get("/doctor/pro/export/download/{job_id}")
    async def doctor_pro_export_download(request: web.Request) -> web.StreamResponse:
        job_id = request.match_info.get("job_id")
        job = get_export_job(job_id)
        if not job or not job.done or job.error:
            raise web.HTTPNotFound(text="Export not ready")
        return await stream_export_file(request, job)

    @routes.post("/doctor/pro/export")
    async def doctor_pro_export(request: web.Request) -> web.StreamResponse:
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": f"Invalid JSON: {exc}"}, status=400)
        name = request.query.get("name")
        filename = _sanitize_filename(name) if name else "workflow.doctor"
        if not filename.endswith(".doctor"):
            filename = f"{filename}.doctor"
        package = None
        try:
            package = build_doctor_file(payload)
            response = web.StreamResponse(
                headers={
                    "Content-Disposition": f"attachment; filename=\"{filename}\"",
                    "Content-Type": "application/octet-stream",
                    "Cache-Control": "no-store",
                }
            )
            await response.prepare(request)
            with package.doctor_path.open("rb") as handle:
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    await response.write(chunk)
            await response.write_eof()
            return response
        except DoctorExportError as exc:
            return web.json_response({"error": exc.message, "details": exc.details}, status=400)
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": str(exc)}, status=500)
        finally:
            if package:
                shutil.rmtree(package.temp_dir, ignore_errors=True)

    @routes.post("/doctor/pro/import/plan")
    async def doctor_pro_import_plan(request: web.Request) -> web.Response:
        _cleanup_staged_uploads()
        reader = await request.multipart()
        part = await reader.next()
        if not part or part.name != "file":
            return web.json_response({"error": "Missing file"}, status=400)
        ensure_runtime_dirs()
        upload_root = mkdtemp_in_staging(prefix="upload-plan-")
        file_path = upload_root / "upload.doctor"
        with file_path.open("wb") as handle:
            while True:
                chunk = await part.read_chunk()
                if not chunk:
                    break
                handle.write(chunk)
        result = None
        try:
            result = plan_from_file(file_path)
        finally:
            if not result or not result.get("ok"):
                shutil.rmtree(upload_root, ignore_errors=True)
        if result and result.get("ok"):
            token = uuid.uuid4().hex
            STAGED_UPLOADS[token] = {"path": upload_root, "created_at": time.time()}
            result["upload_token"] = token
        return web.json_response(result)

    @routes.post("/doctor/pro/import/apply")
    async def doctor_pro_import_apply(request: web.Request) -> web.Response:
        _cleanup_staged_uploads()
        payload = None
        upload_token = request.query.get("upload_token")
        protect_models = request.query.get("protect_models") == "1"
        if request.content_type == "application/json":
            try:
                payload = await request.json()
            except Exception as exc:  # noqa: BLE001
                return web.json_response({"error": f"Invalid JSON: {exc}"}, status=400)
            if not upload_token:
                upload_token = payload.get("upload_token")
            if payload and "protect_models" in payload:
                protect_models = bool(payload.get("protect_models"))
        mode = (
            request.query.get("mode")
            or (payload.get("mode") if payload else None)
            or "full"
        )
        if mode not in {"full", "inputs_only"}:
            return web.json_response({"error": "Invalid mode"}, status=400)
        if upload_token:
            info = STAGED_UPLOADS.pop(upload_token, None)
            if not info:
                return web.json_response({"error": "Upload token not found"}, status=404)
            upload_root = info.get("path")
            if not isinstance(upload_root, Path):
                return web.json_response({"error": "Invalid upload token"}, status=400)
            file_path = upload_root / "upload.doctor"
            if not file_path.exists():
                shutil.rmtree(upload_root, ignore_errors=True)
                return web.json_response({"error": "Upload missing"}, status=400)
            job = await start_apply_job(
                file_path,
                mode=mode,
                cleanup_paths=[upload_root],
                protect_models=protect_models,
            )
            return web.json_response({"ok": True, "job_id": job.job_id})
        reader = await request.multipart()
        part = await reader.next()
        if not part or part.name != "file":
            return web.json_response({"error": "Missing file"}, status=400)
        ensure_runtime_dirs()
        uploads_dir = ensure_staging_subdir(["uploads"])
        job_dir = uploads_dir / f"job-{int(time.time() * 1000)}"
        job_dir.mkdir(parents=True, exist_ok=True)
        file_path = job_dir / "upload.doctor"
        with file_path.open("wb") as handle:
            while True:
                chunk = await part.read_chunk()
                if not chunk:
                    break
                handle.write(chunk)
        job = await start_apply_job(
            file_path,
            mode=mode,
            cleanup_paths=[job_dir],
            protect_models=protect_models,
        )
        return web.json_response({"ok": True, "job_id": job.job_id})

    @routes.get("/doctor/pro/job/{job_id}")
    async def doctor_pro_job_status(request: web.Request) -> web.Response:
        job_id = request.match_info.get("job_id")
        job = get_job(job_id)
        if not job:
            return web.json_response({"ok": False, "error": "Job not found"}, status=404)
        return web.json_response(
            {
                "ok": True,
                "job_id": job.job_id,
                "phase": job.phase,
                "percent": job.percent,
                "logs": job.logs,
                "done": job.done,
                "error": job.error,
                "result": job.result,
                "current_item_name": job.current_item_name,
                "current_item_percent": job.current_item_percent,
                "structure_preview": job.structure_preview,
            }
        )

    @routes.post("/doctor/pro/job/{job_id}/cancel")
    async def doctor_pro_job_cancel(request: web.Request) -> web.Response:
        job_id = request.match_info.get("job_id")
        ok = await cancel_job(job_id)
        if not ok:
            return web.json_response({"ok": False, "error": "Job not found"}, status=404)
        return web.json_response({"ok": True, "job_id": job_id})

    @routes.get("/doctor/pro/job/{job_id}/log")
    async def doctor_pro_job_log(request: web.Request) -> web.Response:
        job_id = request.match_info.get("job_id")
        logs = job_logs(job_id)
        if logs is None:
            return web.Response(text="Job not found", status=404)
        return web.Response(text=logs, content_type="text/plain")

    @routes.post("/doctor/pro/restart")
    async def doctor_pro_restart(_request: web.Request) -> web.Response:
        request_restart()
        return web.json_response({"ok": True})

    @routes.get("/doctor/pro/lease/dev/{package_id}")
    async def doctor_pro_lease_dev_get(request: web.Request) -> web.Response:
        package_id = request.match_info.get("package_id", "")
        lease = load_dev_lease(package_id)
        return web.json_response({"ok": True, "lease": lease.to_dict() if lease else None})

    @routes.post("/doctor/pro/lease/dev/{package_id}")
    async def doctor_pro_lease_dev_post(request: web.Request) -> web.Response:
        package_id = request.match_info.get("package_id", "")
        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001
            return web.json_response({"error": f"Invalid JSON: {exc}"}, status=400)
        expires_at = payload.get("expires_at")
        key = payload.get("key")
        if not isinstance(expires_at, str) or not isinstance(key, str):
            return web.json_response({"error": "Missing expires_at or key"}, status=400)
        try:
            lease = save_dev_lease(package_id, expires_at=expires_at, key=key)
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"ok": True, "lease": lease.to_dict()})

    @routes.get("/doctor/pro/protected/list")
    async def doctor_pro_protected_list(_request: web.Request) -> web.Response:
        root = get_doctor_protected_root()
        packages = []
        if root.exists():
            for child in root.iterdir():
                if child.is_dir():
                    packages.append(child.name)
        return web.json_response({"ok": True, "packages": sorted(packages)})
