import os
from fastapi import APIRouter
from pydantic import BaseModel

router = APIRouter(prefix="/cleanup", tags=["cleanup"])

class CleanupRequest(BaseModel):
    workspace: str = ""

TEMP_PREFIXES = ("_tmp_", "crop_", "loop_ba_")
DEFAULT_WORKSPACE = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "media")

@router.post("")
def auto_cleanup(req: CleanupRequest):
    """Hapus semua file temp (_tmp_, crop_, loop_ba_) di dalam folder workspace.

    Bila workspace kosong, pakai folder media bawaan — cleanup harus bisa
    berjalan kapan pun tanpa menunggu ada file yang dibuka lebih dulu.
    """
    workspace = req.workspace or DEFAULT_WORKSPACE
    if not os.path.isdir(workspace):
        return {"status": "error", "message": "Workspace tidak valid"}

    deleted_files = []
    try:
        for root, dirs, files in os.walk(workspace):
            for file in files:
                if file.startswith(TEMP_PREFIXES):
                    filepath = os.path.join(root, file)
                    try:
                        os.remove(filepath)
                        deleted_files.append(file)
                    except Exception as e:
                        print(f"Gagal hapus {filepath}: {e}")

        return {
            "status": "success",
            "message": f"Berhasil menghapus {len(deleted_files)} file sementara (_tmp_/crop_/loop_ba_).",
            "deleted_count": len(deleted_files),
            "workspace": workspace
        }
    except Exception as e:
        return {"status": "error", "message": str(e)}
