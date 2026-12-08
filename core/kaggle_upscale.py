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
import time

DATASET = "thehanifz/upscale-test-videos"
KERNEL = "thehanifz/video-upscale-test"
MAX_CLIP_SECONDS = 31.0

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.path.join(_REPO_ROOT, "assets", "kaggle")


# ---------------------------------------------------------------------------
# CLI + token
# ---------------------------------------------------------------------------

def kaggle_cli() -> str | None:
    """Path ke Kaggle CLI: env KAGGLE_CLI > venv khusus > PATH.

    Venv dicari di home user yang menjalankan server DAN di home pemilik
    repo (service systemd bisa berjalan sebagai user lain, mis. root,
    sementara venv dipasang user biasa).
    """
    env = os.environ.get("KAGGLE_CLI", "").strip()
    if env and os.path.exists(env):
        return env
    candidates = [
        os.path.expanduser("~/kaggle-venv/bin/kaggle"),
        os.path.normpath(os.path.join(
            _REPO_ROOT, "..", "..", "..", "kaggle-venv", "bin", "kaggle")),
        os.path.expanduser("~/kaggle-venv/Scripts/kaggle.exe"),
    ]
    for cand in candidates:
        if os.path.exists(cand):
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


def kaggle_status() -> dict:
    """Ringkasan koneksi untuk tombol Uji Koneksi (tanpa nilai token)."""
    out = {"cli_found": False, "cli_version": None, "token_set": token_set(),
           "kernel_status": None, "dataset_status": None, "error": None}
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
    rc, so, se = _run_cli_sync(["kernels", "status", KERNEL], timeout=60)
    m = re.search(r"KernelWorkerStatus\.(\w+)", so + se)
    if m:
        out["kernel_status"] = m.group(1)
    rc, so, se = _run_cli_sync(["datasets", "status", DATASET], timeout=60)
    txt = (so + se).strip().lower()
    if "ready" in txt:
        out["dataset_status"] = "ready"
    elif txt:
        out["dataset_status"] = txt.splitlines()[0][:80]
    return out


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
    return {
        "input_path": input_path,
        "output_path": output_path,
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


async def run_kaggle_upscale(ctx, record: dict) -> str:
    from core.jobs import JobError

    plan = record["plan"]
    input_path = plan["input_path"]
    output_path = plan["output_path"]
    workdir = ctx.workdir

    ctx.log(f"▶ Upscale Kaggle: {os.path.basename(input_path)} "
            f"({plan['src_width']}x{plan['src_height']}, "
            f"{plan['src_duration']:.1f} dtk) → 3840x2160")
    if plan["src_height"] != 720:
        ctx.log(f"⚠ Resolusi sumber {plan['src_height']}p — pipa ini "
                "dituning untuk 720p; tetap dijalankan")
    ctx.set_progress(3)

    # 1) Nomor klip berikutnya dari isi dataset
    rc, so, se = await _cli(ctx, ["datasets", "files", DATASET], timeout=120)
    if rc != 0:
        raise JobError(f"Gagal membaca isi dataset: {(se or so)[-300:]}")
    nums = [int(n) for n in re.findall(r"clip(\d+)\.mp4", so)]
    stem = f"clip{(max(nums) + 1) if nums else 1}"
    ctx.log(f"✓ Klip baru: {stem}.mp4 (dataset kini: "
            f"{', '.join('clip%d' % n for n in sorted(nums)) or 'kosong'})")

    # 2) Stage dataset + versi baru
    stage = os.path.join(workdir, "stage")
    os.makedirs(stage, exist_ok=True)
    rc, so, se = await _cli(ctx, ["datasets", "metadata", DATASET, "-p", stage],
                            timeout=120)
    meta_path = os.path.join(stage, "dataset-metadata.json")
    if rc != 0 or not os.path.exists(meta_path):
        raise JobError(f"Gagal mengambil metadata dataset: {(se or so)[-300:]}")
    # Metadata hasil unduhan berformat {"info": {...}} (format baca), sedangkan
    # `datasets version` butuh format unggah {"title", "id", "licenses"} —
    # ubah dari info yang terunduh, fallback ke konstanta dataset bersama.
    try:
        info = json.load(open(meta_path, encoding="utf-8")).get("info", {})
        upload_meta = {
            "title": info.get("title") or "Upscale Test Videos",
            "id": f"{info.get('ownerUser') or 'thehanifz'}/"
                  f"{info.get('datasetSlug') or 'upscale-test-videos'}",
            "licenses": info.get("licenses") or [{"name": "CC0-1.0"}],
        }
    except Exception:
        upload_meta = {"title": "Upscale Test Videos", "id": DATASET,
                       "licenses": [{"name": "CC0-1.0"}]}
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(upload_meta, f)
    shutil.copyfile(input_path, os.path.join(stage, f"{stem}.mp4"))
    ctx.set_progress(8)
    rc, so, se = await _cli(
        ctx, ["datasets", "version", "-p", stage, "-m",
              f"add {stem} via ASMR Tools"], timeout=900)
    if rc != 0:
        raise JobError(f"datasets version gagal: {(se or so)[-300:]}")
    ctx.log(f"✓ Versi dataset baru dibuat untuk {stem}")

    # 3) Tunggu dataset ready
    t0 = time.time()
    while True:
        rc, so, se = await _cli(ctx, ["datasets", "status", DATASET], timeout=60)
        if "ready" in (so + se).lower():
            break
        if time.time() - t0 > 600:
            raise JobError("Dataset tidak kunjung ready (timeout 10 menit)")
        await _sleep_cancellable(ctx, 20)
    ctx.set_progress(25)
    rc, so, se = await _cli(ctx, ["datasets", "files", DATASET], timeout=120)
    listed = sorted(set(re.findall(r"clip\d+\.mp4", so)))
    ctx.log(f"✓ Dataset ready — isi sekarang: {', '.join(listed)}")
    if f"{stem}.mp4" not in listed:
        raise JobError(f"{stem}.mp4 tidak muncul di dataset setelah versioning")

    # 4) Siapkan kernel (TARGETS = klip ini saja) + push
    kdir = os.path.join(workdir, "kernel")
    os.makedirs(kdir, exist_ok=True)
    src = open(os.path.join(ASSETS_DIR, "upscale_test.py"),
               encoding="utf-8").read()
    src, n_sub = re.subn(r'TARGETS = \[.*\]', f'TARGETS = ["{stem}"]', src)
    if n_sub != 1:
        raise JobError("Baris TARGETS tidak ditemukan di skrip kernel aset")
    with open(os.path.join(kdir, "upscale_test.py"), "w",
              encoding="utf-8") as f:
        f.write(src)
    shutil.copyfile(os.path.join(ASSETS_DIR, "kernel-metadata.json"),
                    os.path.join(kdir, "kernel-metadata.json"))
    rc, so, se = await _cli(ctx, ["kernels", "push", "-p", kdir], timeout=600)
    if rc != 0:
        raise JobError(f"kernels push gagal: {(se or so)[-300:]}")
    ctx.set_progress(32)
    ctx.log("✓ Kernel didorong — run dimulai")

    # 5) Verifikasi slug nyata (Kaggle pernah mengganti slug sendiri)
    rc, so, se = await _cli(ctx, ["kernels", "list", "--mine"], timeout=120)
    if "video-upscale-test" in so:
        ctx.log("✓ Slug terverifikasi: thehanifz/video-upscale-test")
    else:
        ctx.log("⚠ Slug video-upscale-test tidak terlihat di kernels list "
                "--mine; pemantauan tetap memakai slug itu")

    # 6) Pantau status kernel
    t0 = time.time()
    last_status = None
    while True:
        rc, so, se = await _cli(ctx, ["kernels", "status", KERNEL], timeout=60)
        status = _kernel_status_of(so + se)
        if status != last_status:
            ctx.log(f"… status kernel: {status or 'tidak terbaca'} "
                    f"({int(time.time() - t0)} dtk)")
            last_status = status
        if status == "COMPLETE":
            break
        if status in ("ERROR", "CANCELLED", "CANCEL_ACKED"):
            raise JobError(f"Kernel berakhir dengan status {status}")
        elapsed = time.time() - t0
        ctx.set_progress(32 + min(50, int(elapsed / 60)))
        if elapsed > 5400:
            raise JobError("Kernel tidak selesai dalam 90 menit (timeout)")
        await _sleep_cancellable(ctx, 60)
    ctx.set_progress(85)
    ctx.log(f"✓ Kernel COMPLETE dalam {int(time.time() - t0)} detik")

    # 7) Ambil output
    outdir = os.path.join(workdir, "output")
    os.makedirs(outdir, exist_ok=True)
    rc, so, se = await _cli(ctx, ["kernels", "output", KERNEL, "-p", outdir],
                            timeout=1200)
    if rc != 0:
        raise JobError(f"kernels output gagal: {(se or so)[-300:]}")
    ctx.set_progress(92)

    # 8) Verifikasi summary.json kernel
    summary_path = os.path.join(outdir, "summary.json")
    if not os.path.exists(summary_path):
        raise JobError("summary.json tidak ada di output kernel")
    summary = json.load(open(summary_path, encoding="utf-8"))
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
    dl = os.path.join(outdir, f"upscaled_{stem}.mp4")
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
