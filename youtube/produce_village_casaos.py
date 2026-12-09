"""Produksi v2 hujan desa DI CASAOS: loop klip 4K -> merge mix Jons ->
finishing (teks ringkas terverifikasi) -> thumbnail -> manifes uploader.
Adaptasi produce_village_new.py (VM) dengan jalur /mnt/nvme/asmr-tools
dan penghapusan berkas antara agar NVMe (43 GB bebas) tidak penuh."""
import json
import os
import subprocess
import sys

REPO = "/mnt/nvme/asmr-tools"
sys.path.insert(0, REPO)
os.chdir(REPO)

MEDIA_V = os.path.join(REPO, "media/video")
MEDIA_A = os.path.join(REPO, "media/audio")
CLIP = os.path.join(MEDIA_V, "Village_porch_rain_4k_jons_new.mp4")
LOOPED = os.path.join(MEDIA_V, "loop_village_porch_new_3h.mp4")
MIX = os.path.join(MEDIA_A, "layer_rain_roof_20261208_044220.m4a")
MERGED = os.path.join(MEDIA_V, "merge_final_village_new_20261208.mp4")
OUTDIR = os.path.join(REPO, "youtube/output")
FINAL = os.path.join(
    OUTDIR, "rain-sounds-for-sleep-rain-on-a-village-porch-3-hours-v2.mp4")
SCENE_TITLE = "Rain on a Village Porch"
MANIFEST = os.path.join(REPO, "youtube/jobs/village-porch-rain-3hour-v2.json")
SOUND_INTRO_FALLBACK = "Rain · Frogs and crickets in some segments"
SOUND_THUMB_FALLBACK = "RAIN · FROGS & CRICKETS"


def run(cmd, label):
    print(f"RUN {label}", flush=True)
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"{label} gagal: {p.stderr[-800:]}")
    print(f"OK {label}", flush=True)


def main():
    from core import finishing as fin
    from core.env import get_thread_flags
    from core.jobs import JOBS_DIR

    os.makedirs(OUTDIR, exist_ok=True)

    cinfo = fin.probe_video(CLIP)
    print(f"klip: {cinfo['width']}x{cinfo['height']} dur={cinfo['duration']:.2f}", flush=True)

    run(["ffmpeg", "-y", *get_thread_flags(),
         "-stream_loop", "831", "-i", CLIP,
         "-t", "10800", "-c", "copy", LOOPED], "loop3h")
    linfo = fin.probe_video(LOOPED)
    print(f"loop: {linfo['width']}x{linfo['height']} dur={linfo['duration']:.2f}", flush=True)

    run(["ffmpeg", "-y", *get_thread_flags(),
         "-i", LOOPED, "-i", MIX,
         "-map", "0:v:0", "-map", "1:a:0",
         "-c:v", "copy", "-c:a", "copy", MERGED], "merge")
    os.remove(LOOPED)
    print("loop dihapus (hemat ruang)", flush=True)

    plan = fin.find_sound_layer_plan(MIX, JOBS_DIR)
    if plan:
        sound_intro, sound_thumb = fin.compose_sound_lines(plan)
        print("sound lines dari plan:", flush=True)
    else:
        sound_intro, sound_thumb = SOUND_INTRO_FALLBACK, SOUND_THUMB_FALLBACK
        print("sound lines dari fallback terverifikasi:", flush=True)
    print(f"intro={sound_intro!r} thumb={sound_thumb!r}", flush=True)

    info = fin.probe_video(MERGED)
    dur, fps, sr = info["duration"], info.get("fps", 24.0), info.get("sample_rate", 44100)
    w, h = info["width"], info["height"]
    print(f"merged: {w}x{h} dur={dur:.2f} fps={fps} sr={sr}", flush=True)

    workdir = os.path.splitext(MERGED)[0] + "_finwork"
    os.makedirs(workdir, exist_ok=True)
    overlay = os.path.join(workdir, "intro_text.png")
    fin.make_overlay_png(overlay, w, h, SCENE_TITLE, fin.MOOD_LINE, sound_intro)

    kfs_head = fin.keyframes_in(MERGED, 10, 40)
    kfs_tail = fin.keyframes_in(MERGED, max(0.0, dur - 60), 60)
    head_end, tail_start = fin.plan_segments(dur, kfs_head, kfs_tail)
    tail_len = dur - tail_start
    print(f"segmen: head 0-{head_end:.2f} · tail {tail_len:.2f}", flush=True)

    head = os.path.join(workdir, "head.mp4")
    run(fin.head_command(MERGED, overlay, head, head_end, fps, sr), "head")
    middle = os.path.join(workdir, "middle.mp4")
    run(fin.middle_command(MERGED, middle, head_end, tail_start), "middle")
    tail = os.path.join(workdir, "tail.mp4")
    run(fin.tail_command(MERGED, tail, tail_start, tail_len, fps, sr), "tail")
    os.remove(MERGED)
    print("merged dihapus (hemat ruang)", flush=True)

    lst = os.path.join(workdir, "concat.txt")
    with open(lst, "w") as f:
        f.write("file 'head.mp4'\nfile 'middle.mp4'\nfile 'tail.mp4'\n")
    run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lst,
         "-c", "copy", FINAL], "concat")

    out_dur = fin.probe_video(FINAL)["duration"]
    print(f"final dur={out_dur:.2f} (sumber {dur:.2f}) size={os.path.getsize(FINAL)}", flush=True)
    if abs(out_dur - dur) > 1.5:
        raise RuntimeError(f"Durasi final menyimpang: {out_dur:.2f} vs {dur:.2f}")

    frame = os.path.join(workdir, "frame.jpg")
    run(["ffmpeg", "-y", "-v", "error", "-ss", "13", "-i", FINAL,
         "-frames:v", "1", "-q:v", "3", frame], "frame")
    thumb_out = os.path.splitext(FINAL)[0] + ".jpg"
    fin.make_thumbnail(frame, thumb_out, fin.duration_badge(dur),
                       sound_thumb, SCENE_TITLE)
    print("THUMB_OK", thumb_out, flush=True)
    import shutil
    shutil.rmtree(workdir, ignore_errors=True)

    m = json.load(open(MANIFEST))
    m["video_file"] = FINAL
    m["thumbnail_file"] = thumb_out
    m.pop("videoId", None)
    m.pop("publishAt", None)
    m.pop("uploaded_at", None)
    m["status"] = "ready"
    json.dump(m, open(MANIFEST, "w"), indent=2, ensure_ascii=False)
    print("MANIFEST_OK", MANIFEST, flush=True)
    print("FINAL_OK", FINAL, flush=True)
    print("PRODUKSI_SELESAI", flush=True)


if __name__ == "__main__":
    main()
