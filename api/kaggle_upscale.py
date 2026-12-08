"""Upscale Kaggle backend — job 720p -> 4K Real-ESRGAN via Kaggle.

Dijalankan sebagai Job (core/jobs.py + core/kaggle_upscale.py): prosesnya
panjang (upload dataset, run GPU, unduh hasil) dan terlepas dari request.
GET /status melayani tombol Uji Koneksi di panel (read-only, tanpa token
yang ditampilkan).
"""
import os
from fastapi import APIRouter, Request, Query, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse

router = APIRouter(prefix="/kaggle-upscale", tags=["kaggle-upscale"])


@router.get("/status")
async def status():
    from core.kaggle_upscale import kaggle_status
    return kaggle_status()


@router.post("/disconnect")
async def disconnect():
    from core.kaggle_upscale import disconnect_kaggle
    return await disconnect_kaggle()


@router.post("/render")
async def render_kaggle_upscale(request: Request):
    from api.jobs import create_job_with_plan
    from core.jobs import attach_stream
    from core.kaggle_upscale import plan_kaggle_upscale

    try:
        data = await request.json()
        input_path = data.get("input_path", "").strip()
        basename = os.path.splitext(os.path.basename(input_path))[0]
        label = f"Upscale Kaggle · {basename or 'video'} → 4K"
        record = await create_job_with_plan(
            "kaggle-upscale", label, data, plan_kaggle_upscale)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)

    return StreamingResponse(
        attach_stream(record["id"]),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _is_allowed_download_path(path: str) -> bool:
    from core.jobs import JOBS_DIR

    full = os.path.realpath(path)
    allowed_roots = [
        os.path.realpath(os.path.join(_REPO_ROOT, "media")),
        os.path.realpath(os.environ.get("ASMR_LIBRARY_DIR", os.path.join(_REPO_ROOT, "library"))),
        os.path.realpath(JOBS_DIR),
    ]
    for root in allowed_roots:
        try:
            if os.path.commonpath([root, full]) == root and full != root:
                return True
        except ValueError:
            continue
    return False


@router.get("/download")
async def download_file(path: str = Query(..., description="Absolute path to file")):
    if not path:
        raise HTTPException(status_code=400, detail="Path is required")
    if not _is_allowed_download_path(path):
        raise HTTPException(status_code=403, detail="Akses path di luar folder media ditolak")
    full = os.path.realpath(path)
    if not os.path.isfile(full):
        raise HTTPException(status_code=404, detail="File not found")
    filename = os.path.basename(full)
    return FileResponse(full, media_type="application/octet-stream", filename=filename)
