"""Upscale Kaggle — 720p -> 4K (3840x2160) Real-ESRGAN lewat Kaggle.

Mengikuti "Instruksi Upscale Video 720p ke 4K Memakai Kaggle" (Kevin via L,
terbukti end-to-end 8 Des 2026):

- Akun bersama ``thehanifz``; dataset ``thehanifz/upscale-test-videos``,
  kernel ``thehanifz/video-upscale-test`` (script Lampiran A, aset di
  ``assets/kaggle/`` — satu-satunya yang diubah per run adalah TARGETS).
- Target SELALU 2160p. Bukan 2880p, bukan ComfyUI.
- Token API (``KGAT_...``) HANYA dibaca dari environment proses server
  (``KAGGLE_API_TOKEN``). Tidak pernah ditulis ke berkas/log/repo.
- Klip sumber maks ~30 detik (pipa ini dirancang untuk klip pendek).

Alur job: tentukan nomor klip berikutnya -> versi dataset baru -> tunggu
ready -> push kernel -> pantau status -> unduh output -> verifikasi
summary.json + ffprobe -> salin hasil ke folder library.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

DEFAULT_OWNER = "thehanifz"
DEFAULT_DATASET_SLUG = "upscale-test-videos"
DEFAULT_KERNEL_SLUG = "video-upscale-test"
DATASET = f"{DEFAULT_OWNER}/{DEFAULT_DATASET_SLUG}"
KERNEL = f"{DEFAULT_OWNER}/{DEFAULT_KERNEL_SLUG}"
MAX_CLIP_SECONDS = 31.0

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.path.join(_REPO_ROOT, "assets", "kaggle")


# ---------------------------------------------------------------------------
# CLI + token
# ---------------------------------------------------------------------------

def kaggle_cli() -> str | None:
    """Path ke Kaggle CLI: env KAGGLE_CLI > venv aktif > venv khusus > PATH.

    Mengecek direktori interpreter aktif (tempat ``pip install -r
    requirements.txt`` memasang CLI), home user yang menjalankan server,
    home pemilik repo (untuk service systemd), serta PATH.
    """
    env = os.environ.get("KAGGLE_CLI", "").strip()
    if env and os.path.isfile(env):
        return env
    py_bin = os.path.dirname(os.path.abspath(sys.executable))
    candidates = [
        os.path.join(py_bin, "kaggle.exe"),
        os.path.join(py_bin, "kaggle"),
        os.path.expanduser("~/kaggle-venv/bin/kaggle"),
        os.path.normpath(os.path.join(
            _REPO_ROOT, "..", "..", "..", "kaggle-venv", "bin", "kaggle")),
        os.path.expanduser("~/kaggle-venv/Scripts/kaggle.exe"),
    ]
    for cand in candidates:
        if os.path.isfile(cand):
            return cand
    return shutil.which("kaggle")


def token_set() -> bool:
    return bool(os.environ.get("KAGGLE_API_TOKEN", "").strip())


def _cli_env() -> dict:
    env = dict(os.environ)
    return env


def _run_cli_sync(args: list[str], timeout: int = 60) -> tuple[int, str, str]:
    cli = kaggle_cli()
    if not cli:
        return 127, "", "Kaggle CLI tidak ditemukan"
    try:
        p = subprocess.run([cli, *args], capture_output=True, text=True,
                           timeout=timeout, env=_cli_env())
        return p.returncode, p.stdout or "", p.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout {timeout}s"


def current_kaggle_username() -> str | None:
    """Ambil username pemilik KAGGLE_API_TOKEN (atau env KAGGLE_USERNAME)."""
    explicit = os.environ.get("KAGGLE_USERNAME", "").strip()
    if explicit:
        return explicit
    if not token_set():
        return None
    try:
        from kaggle.api.kaggle_api_extended import KaggleApi

        api = KaggleApi()
        api.authenticate()
        user = api.get_config_value(api.CONFIG_NAME_USER)
        return str(user).strip() if user else None
    except (Exception, SystemExit):
        return None


def resolve_kaggle_targets() -> tuple[str, str, str]:
    """Tentukan (owner, dataset_slug_full, kernel_slug_full) untuk token aktif."""
    owner = current_kaggle_username() or DEFAULT_OWNER
    dataset = os.environ.get("KAGGLE_DATASET", "").strip() or f"{owner}/{DEFAULT_DATASET_SLUG}"
    kernel = os.environ.get("KAGGLE_KERNEL", "").strip() or f"{owner}/{DEFAULT_KERNEL_SLUG}"
    if "/" in dataset and not os.environ.get("KAGGLE_USERNAME", "").strip():
        owner = dataset.split("/", 1)[0]
    return owner, dataset, kernel


def _gpu_quota_info() -> dict | None:
    """Ambil sisa kuota GPU mingguan Kaggle (best-effort, None bila gagal)."""
    try:
        from kaggle.api.kaggle_api_extended import KaggleApi

        api = KaggleApi()
        api.authenticate()
        with api.build_kaggle_client() as client:
            resp = client.kernels.kernels_api_client.get_accelerator_quota_statistics()
        gq = getattr(resp, "gpu_quota", None)
        if gq is None:
            return None
        used_s = gq.time_used.total_seconds() if gq.time_used else 0.0
        total_s = gq.total_time_allowed.total_seconds() if gq.total_time_allowed else 0.0
        rem_s = max(0.0, total_s - used_s)
        refresh = getattr(resp, "quota_refresh_time", None)
        return {
            "used_hours": round(used_s / 3600.0, 1),
            "total_hours": round(total_s / 3600.0, 1),
            "remaining_hours": round(rem_s / 3600.0, 1),
            "refresh_at": refresh.isoformat() if refresh else None,
        }
    except (Exception, SystemExit):
        return None


def _is_not_found_msg(msg: str) -> bool:
    low = msg.lower()
    return any(tok in low for tok in ("404", "not found", "cannot access", "does not exist"))


def _is_auth_error_msg(msg: str) -> bool:
    low = msg.lower()
    return any(tok in low for tok in ("401", "unauthorized", "credential")) or (
        ("403" in low or "forbidden" in low) and "cannot access" not in low
    )


def kaggle_status() -> dict:
    """Ringkasan koneksi untuk tombol Uji Koneksi (tanpa nilai token)."""
    out = {"cli_found": False, "cli_version": None, "token_set": token_set(),
           "owner": None, "dataset": DATASET, "kernel": KERNEL,
           "kernel_status": None, "dataset_status": None,
           "gpu_quota": None, "ready": False, "error": None}
    cli = kaggle_cli()
    if not cli:
        out["error"] = "Kaggle CLI tidak ditemukan di server"
        return out
    out["cli_found"] = True
    rc, so, _ = _run_cli_sync(["--version"], timeout=30)
    m = re.search(r"Kaggle CLI\s+(\S+)", so)
    if m:
        out["cli_version"] = m.group(1)
    if not out["token_set"]:
        out["error"] = ("KAGGLE_API_TOKEN belum dipasang di environment "
                        "server — status kernel/dataset tidak bisa dicek")
        return out

    detected_user = current_kaggle_username()
    owner, dataset, kernel = resolve_kaggle_targets()
    out["owner"] = owner
    out["dataset"] = dataset
    out["kernel"] = kernel

    errors = []
    rc_k, so_k, se_k = _run_cli_sync(["kernels", "status", kernel], timeout=60)
    m = re.search(r"KernelWorkerStatus\.(\w+)", so_k + se_k)
    kernel_ok = False
    if m:
        out["kernel_status"] = m.group(1)
        kernel_ok = True
    elif rc_k != 0:
        msg = (se_k or so_k).strip()
        if detected_user and (_is_not_found_msg(msg) or "403" in msg.lower() or "forbidden" in msg.lower()):
            out["kernel_status"] = "belum dibuat (otomatis saat upscale)"
            kernel_ok = True
        elif _is_auth_error_msg(msg) or ("403" in msg.lower() and not detected_user):
            errors.append("Autentikasi Kaggle gagal — periksa KAGGLE_API_TOKEN")
        elif msg:
            errors.append(f"kernels status: {msg.splitlines()[-1][:120]}")

    rc_d, so_d, se_d = _run_cli_sync(["datasets", "status", dataset], timeout=60)
    txt = (so_d + se_d).strip().lower()
    dataset_ok = False
    if rc_d == 0 and "ready" in txt:
        out["dataset_status"] = "ready"
        dataset_ok = True
    elif rc_d != 0:
        msg = (se_d or so_d).strip()
        if detected_user and (_is_not_found_msg(msg) or "403" in msg.lower() or "forbidden" in msg.lower()):
            out["dataset_status"] = "belum dibuat (otomatis saat upscale)"
            dataset_ok = True
        elif _is_auth_error_msg(msg) or ("403" in msg.lower() and not detected_user):
            if not any("Autentikasi Kaggle gagal" in e for e in errors):
                errors.append("Autentikasi Kaggle gagal — periksa KAGGLE_API_TOKEN")
        elif msg:
            errors.append(f"datasets status: {msg.splitlines()[-1][:120]}")
    elif txt:
        out["dataset_status"] = txt.splitlines()[0][:80]
    if errors:
        out["error"] = "; ".join(errors)
    else:
        out["gpu_quota"] = _gpu_quota_info()
    out["ready"] = bool(
        out["cli_found"]
        and out["token_set"]
        and not out["error"]
        and dataset_ok
        and kernel_ok
    )
    return out


async def disconnect_kaggle() -> dict:
    """Reset status panel & batalkan job kaggle-upscale lokal yang aktif."""
    from core.jobs import STATUS_QUEUED, STATUS_RUNNING, cancel_job, list_job_records

    cancelled = []
    for r in list_job_records():
        if (
            r.get("type") == "kaggle-upscale"
            and r.get("status") in (STATUS_RUNNING, STATUS_QUEUED)
        ):
            await cancel_job(r["id"])
            cancelled.append(r["id"])
    return {"ok": True, "cancelled_jobs": cancelled}


# ---------------------------------------------------------------------------
# Probe
# ---------------------------------------------------------------------------

def probe_full(path: str) -> dict:
    """ffprobe lengkap: resolusi, fps, durasi, audio."""
    cmd = ["ffprobe", "-v", "error",
           "-show_entries",
           "format=duration:stream=codec_type,width,height,avg_frame_rate",
           "-of", "json", path]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    info = json.loads(p.stdout or "{}")
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    fps = 0.0
    fr = v.get("avg_frame_rate", "0/1")
    try:
        num, den = fr.split("/")
        fps = float(num) / float(den) if float(den) else 0.0
    except Exception:
        fps = 0.0
    return {
        "width": v.get("width"), "height": v.get("height"),
        "fps": round(fps, 3),
        "duration": float(info.get("format", {}).get("duration", 0) or 0),
        "has_audio": any(s.get("codec_type") == "audio" for s in streams),
        "has_video": bool(v),
    }


# ---------------------------------------------------------------------------
# Plan
# ---------------------------------------------------------------------------

def plan_kaggle_upscale(payload: dict, workdir: str) -> dict:
    from core.jobs import STATUS_QUEUED, STATUS_RUNNING, list_job_records

    current_job_id = os.path.basename(os.path.normpath(workdir))
    for r in list_job_records():
        if (
            r.get("id") != current_job_id
            and r.get("type") == "kaggle-upscale"
            and r.get("status") in (STATUS_RUNNING, STATUS_QUEUED)
        ):
            raise ValueError(
                f"Masih ada job Upscale Kaggle yang berjalan ({r.get('id')}) — "
                "tunggu selesai atau batalkan dulu agar tidak menimpa dataset/kernel bersama"
            )

    input_path = (payload.get("input_path") or "").strip()
    if not input_path:
        raise ValueError("Pilih file video dulu")
    if not os.path.exists(input_path):
        raise ValueError(f"File tidak ditemukan: {input_path}")
    if not kaggle_cli():
        raise ValueError("Kaggle CLI tidak ditemukan di server "
                         "(pasang di ~/kaggle-venv atau set KAGGLE_CLI)")
    if not token_set():
        raise ValueError("KAGGLE_API_TOKEN belum dipasang di environment "
                         "server — upscale tidak bisa jalan")
    info = probe_full(input_path)
    if not info["has_video"]:
        raise ValueError("File tidak punya trek video yang terbaca")
    if info["duration"] <= 0:
        raise ValueError("Durasi file tidak terbaca")
    if info["duration"] > MAX_CLIP_SECONDS:
        raise ValueError(
            f"Klip terlalu panjang ({info['duration']:.1f} dtk) — pipa "
            f"Kaggle ini untuk klip pendek maks {MAX_CLIP_SECONDS:.0f} detik")
    stem = os.path.splitext(os.path.basename(input_path))[0]
    output_path = os.path.join(os.path.dirname(os.path.abspath(input_path)),
                               f"upscaled_{stem}.mp4")
    owner, dataset, kernel = resolve_kaggle_targets()
    return {
        "input_path": input_path,
        "output_path": output_path,
        "owner": owner,
        "dataset": dataset,
        "kernel": kernel,
        "src_width": info["width"], "src_height": info["height"],
        "src_fps": info["fps"], "src_duration": info["duration"],
        "src_has_audio": info["has_audio"],
        "segments_total": 0,
    }


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------

async def _cli(ctx, args: list[str], timeout: int = 300) -> tuple[int, str, str]:
    cli = kaggle_cli()
    proc = await asyncio.create_subprocess_exec(
        cli, *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=_cli_env())
    ctx.proc = proc
    try:
        so, se = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise TimeoutError(f"kaggle {' '.join(args[:2])} timeout {timeout}s")
    finally:
        ctx.proc = None
    return proc.returncode, so.decode("utf-8", "replace"), se.decode("utf-8", "replace")


def _kernel_status_of(text: str) -> str | None:
    m = re.search(r"KernelWorkerStatus\.(\w+)", text)
    return m.group(1) if m else None


async def _sleep_cancellable(ctx, seconds: float):
    waited = 0.0
    while waited < seconds:
        if ctx.cancel_event.is_set():
            from core.jobs import JobCancelled
            raise JobCancelled("Job dibatalkan.")
        await asyncio.sleep(min(5.0, seconds - waited))
        waited += 5.0


_RE_GPU_FRAME = re.compile(r"gpu(\d+):\s*(\d+)/(\d+)\s*frames")


def _iter_kernel_logs(kernel: str):
    """Yield live SSE log event dicts from Kaggle for a running kernel."""
    if not token_set():
        return
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    yield from api.kernels_logs_stream(kernel)


async def _poll_kernel_until_done(
    ctx,
    kernel: str,
    poll_interval: float = 30.0,
    heartbeat_interval: float = 60.0,
) -> float:
    """Pantau status kernel sambil meneruskan live log stream & heartbeat."""
    from core.jobs import JobCancelled, JobError

    t0 = time.time()
    last_status = None
    last_activity = [t0]
    gpu_ratios: dict[str, float] = {}
    loop = asyncio.get_running_loop()
    log_queue: asyncio.Queue[str | None] = asyncio.Queue()
    stop_event = threading.Event()

    def _enqueue(val: str | None) -> None:
        try:
            loop.call_soon_threadsafe(log_queue.put_nowait, val)
        except RuntimeError:
            pass

    def _stream_worker():
        seen_count = 0
        while not stop_event.is_set():
            try:
                for idx, ev in enumerate(_iter_kernel_logs(kernel)):
                    if stop_event.is_set():
                        break
                    if idx < seen_count:
                        continue
                    seen_count = idx + 1
                    data = ev.get("data") if isinstance(ev, dict) else None
                    if not data:
                        continue
                    for line in str(data).splitlines():
                        line = line.strip()
                        if line:
                            _enqueue(line)
                break
            except ValueError:
                break
            except (Exception, SystemExit):
                if stop_event.wait(4.0):
                    break
        _enqueue(None)

    def _emit_kaggle_line(line: str):
        last_activity[0] = time.time()
        m = _RE_GPU_FRAME.search(line)
        if m:
            gid, done_f, total_f = m.group(1), int(m.group(2)), max(1, int(m.group(3)))
            gpu_ratios[gid] = min(1.0, done_f / total_f)
            avg_ratio = sum(gpu_ratios.values()) / len(gpu_ratios)
            pct = 35 + int(45 * avg_ratio)
            ctx.set_progress(pct)
            ctx.log(f"[kaggle] {line}", progress=pct)
            return
        ctx.log(f"[kaggle] {line}", progress=ctx.record.get("progress", 32))

    async def _drain_queue():
        while True:
            item = await log_queue.get()
            if item is None:
                break
            _emit_kaggle_line(item)

    stream_thread = threading.Thread(target=_stream_worker, daemon=True)
    stream_thread.start()
    drain_task = asyncio.create_task(_drain_queue())

    try:
        while True:
            rc, so, se = await _cli(ctx, ["kernels", "status", kernel], timeout=60)
            status = _kernel_status_of(so + se)
            now = time.time()
            elapsed = now - t0
            if not gpu_ratios:
                ctx.set_progress(32 + min(50, int(elapsed / 60)))
            if status != last_status or (now - last_activity[0]) >= heartbeat_interval:
                mins = elapsed / 60.0
                ctx.log(f"… status kernel: {status or 'tidak terbaca'} "
                        f"({int(elapsed)} dtk / {mins:.1f} mnt)",
                        progress=ctx.record.get("progress", 32))
                last_status = status
                last_activity[0] = now
            if status == "COMPLETE":
                return elapsed
            if status in ("ERROR", "CANCELLED", "CANCEL_ACKED"):
                raise JobError(f"Kernel berakhir dengan status {status}")
            if elapsed > 5400:
                raise JobError("Kernel tidak selesai dalam 90 menit (timeout)")
            await _sleep_cancellable(ctx, poll_interval)
    except JobCancelled:
        ctx.log("⚠ Job lokal dibatalkan — run kernel di Kaggle mungkin masih "
                "berjalan dan memakan kuota.")
        raise
    finally:
        stop_event.set()
        try:
            await asyncio.wait_for(drain_task, timeout=2.0)
        except asyncio.TimeoutError:
            drain_task.cancel()
        while not log_queue.empty():
            item = log_queue.get_nowait()
            if item is not None:
                _emit_kaggle_line(item)


async def run_kaggle_upscale(ctx, record: dict) -> str:
    from core.jobs import JobError

    plan = record["plan"]
    input_path = plan["input_path"]
    output_path = plan["output_path"]
    dataset = plan.get("dataset") or DATASET
    kernel = plan.get("kernel") or KERNEL
    owner = plan.get("owner") or dataset.split("/", 1)[0]
    dataset_slug = dataset.split("/", 1)[-1]
    kernel_slug = kernel.split("/", 1)[-1]
    # Kaggle CLI on Windows crashes if -p contains POSIX '/' (its upload
    # cache key only replaces os.path.sep, leaving '/' unescaped).
    workdir = os.path.abspath(ctx.workdir)

    ctx.log(f"▶ Upscale Kaggle ({owner}): {os.path.basename(input_path)} "
            f"({plan['src_width']}x{plan['src_height']}, "
            f"{plan['src_duration']:.1f} dtk) → 3840x2160")
    if plan["src_height"] != 720:
        ctx.log(f"⚠ Resolusi sumber {plan['src_height']}p — pipa ini "
                "dituning untuk 720p; tetap dijalankan")
    ctx.set_progress(3)

    stem = plan.get("stem")
    if not plan.get("dataset_ready") and not plan.get("kernel_pushed"):
        dataset_exists = plan.get("dataset_exists")
        # 1) Cek apakah dataset sudah ada & tentukan nomor klip berikutnya
        if not stem:
            rc, so, se = await _cli(ctx, ["datasets", "files", dataset], timeout=120)
            if rc == 0:
                dataset_exists = True
                nums = [int(n) for n in re.findall(r"clip(\d+)\.mp4", so)]
                stem = f"clip{(max(nums) + 1) if nums else 1}"
                ctx.log(f"✓ Klip baru: {stem}.mp4 (dataset {dataset} sebelumnya: "
                        f"{', '.join('clip%d' % n for n in sorted(nums)) or 'kosong'})")
            else:
                err_txt = (se or so).strip()
                if _is_auth_error_msg(err_txt):
                    raise JobError(f"Gagal membaca isi dataset {dataset}: {err_txt[-300:]}")
                rc_st, so_st, se_st = await _cli(ctx, ["datasets", "status", dataset], timeout=60)
                st_txt = (se_st or so_st).strip()
                if rc_st != 0 and not _is_auth_error_msg(st_txt):
                    dataset_exists = False
                    stem = "clip1"
                    ctx.log(f"ℹ Dataset {dataset} belum ada — akan dibuat otomatis dengan {stem}.mp4")
                else:
                    raise JobError(f"Gagal membaca isi dataset {dataset}: {err_txt[-300:]}")
            plan["stem"] = stem
            plan["dataset_exists"] = dataset_exists
            ctx.save()
        else:
            if dataset_exists is None:
                dataset_exists = True
            ctx.log(f"↻ Melanjutkan dari checkpoint klip {stem}.mp4")

        # 2) Stage dataset + buat baru (create) atau versi baru (version)
        stage = os.path.join(workdir, "stage")
        os.makedirs(stage, exist_ok=True)
        meta_path = os.path.join(stage, "dataset-metadata.json")
        if dataset_exists:
            rc, so, se = await _cli(ctx, ["datasets", "metadata", dataset, "-p", stage],
                                    timeout=120)
            if rc != 0 or not os.path.exists(meta_path):
                raise JobError(f"Gagal mengambil metadata dataset: {(se or so)[-300:]}")
            # Metadata hasil unduhan berformat {"info": {...}} (format baca), sedangkan
            # `datasets version` butuh format unggah {"title", "id", "licenses"} —
            # ubah dari info yang terunduh, fallback ke target dataset aktif.
            try:
                with open(meta_path, encoding="utf-8") as f:
                    info = json.load(f).get("info", {})
                upload_meta = {
                    "title": info.get("title") or "Upscale Test Videos",
                    "id": f"{info.get('ownerUser') or owner}/"
                          f"{info.get('datasetSlug') or dataset_slug}",
                    "licenses": info.get("licenses") or [{"name": "CC0-1.0"}],
                }
            except Exception:
                upload_meta = {"title": "Upscale Test Videos", "id": dataset,
                               "licenses": [{"name": "CC0-1.0"}]}
        else:
            upload_meta = {
                "title": "Upscale Test Videos",
                "id": dataset,
                "licenses": [{"name": "CC0-1.0"}],
            }

        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(upload_meta, f)
        shutil.copyfile(input_path, os.path.join(stage, f"{stem}.mp4"))
        ctx.set_progress(8)

        if dataset_exists:
            rc, so, se = await _cli(
                ctx, ["datasets", "version", "-p", stage, "-m",
                      f"add {stem} via ASMR Tools"], timeout=900)
            if rc != 0:
                raise JobError(f"datasets version gagal: {(se or so)[-300:]}")
            ctx.log(f"✓ Versi dataset baru dibuat untuk {stem}")
        else:
            rc, so, se = await _cli(ctx, ["datasets", "create", "-p", stage], timeout=900)
            if rc != 0:
                raise JobError(f"datasets create gagal: {(se or so)[-300:]}")
            plan["dataset_exists"] = True
            ctx.save()
            ctx.log(f"✓ Dataset baru {dataset} dibuat dengan {stem}.mp4")

        # 3) Tunggu dataset ready
        t0 = time.time()
        while True:
            rc, so, se = await _cli(ctx, ["datasets", "status", dataset], timeout=60)
            if "ready" in (so + se).lower():
                break
            if time.time() - t0 > 600:
                raise JobError("Dataset tidak kunjung ready (timeout 10 menit)")
            await _sleep_cancellable(ctx, 20)
        ctx.set_progress(25)
        rc, so, se = await _cli(ctx, ["datasets", "files", dataset], timeout=120)
        listed = sorted(set(re.findall(r"clip\d+\.mp4", so)))
        ctx.log(f"✓ Dataset ready — isi sekarang: {', '.join(listed)}")
        if f"{stem}.mp4" not in listed:
            raise JobError(f"{stem}.mp4 tidak muncul di dataset setelah upload")
        plan["dataset_ready"] = True
        ctx.save()
    else:
        ctx.log(f"↻ Checkpoint dataset {stem}.mp4 sudah siap — melewati upload")

    if not plan.get("kernel_pushed"):
        # 4) Siapkan kernel (TARGETS = klip ini saja, metadata dinamis) + push
        kdir = os.path.join(workdir, "kernel")
        os.makedirs(kdir, exist_ok=True)
        with open(os.path.join(ASSETS_DIR, "upscale_test.py"), encoding="utf-8") as f:
            src = f.read()
        src, n_sub = re.subn(r'TARGETS = \[.*\]', f'TARGETS = ["{stem}"]', src)
        if n_sub != 1:
            raise JobError("Baris TARGETS tidak ditemukan di skrip kernel aset")
        with open(os.path.join(kdir, "upscale_test.py"), "w",
                  encoding="utf-8") as f:
            f.write(src)
        with open(os.path.join(ASSETS_DIR, "kernel-metadata.json"), encoding="utf-8") as f:
            kmeta = json.load(f)
        kmeta["id"] = kernel
        kmeta["dataset_sources"] = [dataset]
        with open(os.path.join(kdir, "kernel-metadata.json"), "w", encoding="utf-8") as f:
            json.dump(kmeta, f)
        rc, so, se = await _cli(ctx, ["kernels", "push", "-p", kdir], timeout=600)
        if rc != 0:
            raise JobError(f"kernels push gagal: {(se or so)[-300:]}")
        plan["kernel_pushed"] = True
        ctx.save()
        ctx.set_progress(32)
        ctx.log(f"✓ Kernel didorong ({kernel}) — run dimulai")

        # 5) Verifikasi slug nyata (Kaggle pernah mengganti slug sendiri)
        rc, so, se = await _cli(ctx, ["kernels", "list", "--mine"], timeout=120)
        if kernel_slug in so:
            ctx.log(f"✓ Slug terverifikasi: {kernel}")
        else:
            ctx.log(f"⚠ Slug {kernel_slug} tidak terlihat di kernels list "
                    "--mine; pemantauan tetap memakai slug itu")
    else:
        ctx.log(f"↻ Kernel untuk {stem} sudah didorong — langsung pantau status")

    # 6) Pantau status kernel (realtime stream log + heartbeat)
    if not plan.get("kernel_complete"):
        elapsed = await _poll_kernel_until_done(ctx, kernel)
        plan["kernel_complete"] = True
        ctx.save()
        ctx.set_progress(85)
        ctx.log(f"✓ Kernel COMPLETE dalam {int(elapsed)} detik")
    else:
        ctx.log("↻ Kernel sudah tercatat COMPLETE")

    # 7) Ambil output
    outdir = os.path.join(workdir, "output")
    os.makedirs(outdir, exist_ok=True)
    summary_path = os.path.join(outdir, "summary.json")
    dl = os.path.join(outdir, f"upscaled_{stem}.mp4")
    if not (plan.get("output_downloaded") and os.path.exists(summary_path) and os.path.exists(dl)):
        rc, so, se = await _cli(ctx, ["kernels", "output", kernel, "-p", outdir],
                                timeout=1200)
        if rc != 0:
            raise JobError(f"kernels output gagal: {(se or so)[-300:]}")
        plan["output_downloaded"] = True
        ctx.save()
    ctx.set_progress(92)

    # 8) Verifikasi summary.json kernel
    if not os.path.exists(summary_path):
        raise JobError("summary.json tidak ada di output kernel")
    with open(summary_path, encoding="utf-8") as f:
        summary = json.load(f)
    target = next((t for t in summary.get("targets", [])
                   if t.get("input", "").endswith(f"{stem}.mp4")), None)
    if target is None:
        raise JobError(f"summary.json tidak memuat target {stem}")
    worker_rcs = [target.get(f"worker{g}_rc") for g in range(4)
                  if f"worker{g}_rc" in target]
    if not summary.get("ok") or not target.get("ok"):
        raise JobError(f"summary kernel menyatakan gagal: "
                       f"{json.dumps(target)[:300]}")
    if target.get("upscaled_frames") != target.get("frames"):
        raise JobError(f"Frame tidak lengkap: {target.get('upscaled_frames')}"
                       f" dari {target.get('frames')}")
    if any(rc != 0 for rc in worker_rcs):
        raise JobError(f"Worker GPU gagal: rc={worker_rcs}")
    ctx.log(f"✓ summary.json OK — {target['frames']} frame, upscale "
            f"{target.get('upscale_seconds')} dtk, total kernel "
            f"{summary.get('total_seconds')} dtk, hasil "
            f"{target.get('output_mb')} MB")

    # 9) Verifikasi ffprobe hasil unduhan
    if not os.path.exists(dl):
        raise JobError(f"File hasil upscaled_{stem}.mp4 tidak ada di output")
    v = probe_full(dl)
    problems = []
    if (v["width"], v["height"]) != (3840, 2160):
        problems.append(f"resolusi {v['width']}x{v['height']} != 3840x2160")
    if abs(v["fps"] - plan["src_fps"]) > 0.1:
        problems.append(f"fps {v['fps']} != sumber {plan['src_fps']}")
    if abs(v["duration"] - plan["src_duration"]) > 0.6:
        problems.append(f"durasi {v['duration']:.2f} != sumber "
                        f"{plan['src_duration']:.2f}")
    if v["has_audio"] != plan["src_has_audio"]:
        problems.append("kehadiran trek audio tidak cocok dengan sumber")
    if problems:
        raise JobError("Verifikasi hasil gagal: " + "; ".join(problems))

    # 10) Salin ke library
    shutil.copyfile(dl, output_path)
    size_mb = os.path.getsize(output_path) / 1e6
    ctx.set_progress(100)
    ctx.log(f"✓ Selesai: {output_path} ({size_mb:.1f} MB) — 3840x2160, "
            f"{v['fps']} fps, {v['duration']:.1f} dtk"
            f"{', audio utuh' if v['has_audio'] else ''}")
    ctx.log("Catatan: upscale per frame bisa menimbulkan flicker halus — "
            "penilaian kualitas visual ada di peninjau.")
    ctx.emit({"status": "all_done", "output": output_path,
              "final_size": f"{size_mb:.1f} MB"})
    return output_path
