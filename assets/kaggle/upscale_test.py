# Video upscale proof: 720p -> Real-ESRGAN x4 -> downscale 4K (3840x2160), frames split across all GPUs.
# Standalone RRDBNet (no basicsr). Workers are separate processes, one per GPU.
import subprocess, sys, json, time, glob, pathlib, os, shutil, threading

WORKER = r'''
import torch, torch.nn as nn, torch.nn.functional as F
import sys, json, time, pathlib
from PIL import Image
import numpy as np

def make_layer(block, n, **kw):
    return nn.Sequential(*[block(**kw) for _ in range(n)])

class ResidualDenseBlock(nn.Module):
    def __init__(self, num_feat=64, num_grow_ch=32):
        super().__init__()
        self.conv1 = nn.Conv2d(num_feat, num_grow_ch, 3, 1, 1)
        self.conv2 = nn.Conv2d(num_feat + num_grow_ch, num_grow_ch, 3, 1, 1)
        self.conv3 = nn.Conv2d(num_feat + 2 * num_grow_ch, num_grow_ch, 3, 1, 1)
        self.conv4 = nn.Conv2d(num_feat + 3 * num_grow_ch, num_grow_ch, 3, 1, 1)
        self.conv5 = nn.Conv2d(num_feat + 4 * num_grow_ch, num_feat, 3, 1, 1)
        self.lrelu = nn.LeakyReLU(0.2, inplace=True)
    def forward(self, x):
        x1 = self.lrelu(self.conv1(x))
        x2 = self.lrelu(self.conv2(torch.cat((x, x1), 1)))
        x3 = self.lrelu(self.conv3(torch.cat((x, x1, x2), 1)))
        x4 = self.lrelu(self.conv4(torch.cat((x, x1, x2, x3), 1)))
        x5 = self.conv5(torch.cat((x, x1, x2, x3, x4), 1))
        return x5 * 0.2 + x

class RRDB(nn.Module):
    def __init__(self, num_feat, num_grow_ch=32):
        super().__init__()
        self.rdb1 = ResidualDenseBlock(num_feat, num_grow_ch)
        self.rdb2 = ResidualDenseBlock(num_feat, num_grow_ch)
        self.rdb3 = ResidualDenseBlock(num_feat, num_grow_ch)
    def forward(self, x):
        out = self.rdb3(self.rdb2(self.rdb1(x)))
        return out * 0.2 + x

class RRDBNet(nn.Module):
    def __init__(self, num_in_ch=3, num_out_ch=3, scale=4, num_feat=64, num_block=23, num_grow_ch=32):
        super().__init__()
        self.conv_first = nn.Conv2d(num_in_ch, num_feat, 3, 1, 1)
        self.body = make_layer(RRDB, num_block, num_feat=num_feat, num_grow_ch=num_grow_ch)
        self.conv_body = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
        self.conv_up1 = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
        self.conv_up2 = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
        self.conv_hr = nn.Conv2d(num_feat, num_feat, 3, 1, 1)
        self.conv_last = nn.Conv2d(num_feat, num_out_ch, 3, 1, 1)
        self.lrelu = nn.LeakyReLU(0.2, inplace=True)
    def forward(self, x):
        feat = self.conv_first(x)
        feat = feat + self.conv_body(self.body(feat))
        feat = self.lrelu(self.conv_up1(F.interpolate(feat, scale_factor=2, mode="nearest")))
        feat = self.lrelu(self.conv_up2(F.interpolate(feat, scale_factor=2, mode="nearest")))
        return self.conv_last(self.lrelu(self.conv_hr(feat)))

def tile_forward(model, img, tile=320, pad=12):
    _, _, h, w = img.shape
    out = torch.zeros((1, 3, h * 4, w * 4), dtype=img.dtype, device=img.device)
    for y in range(0, h, tile):
        for x in range(0, w, tile):
            tw, th = min(tile, w - x), min(tile, h - y)
            x0, y0 = max(x - pad, 0), max(y - pad, 0)
            x1, y1 = min(x + tw + pad, w), min(y + th + pad, h)
            patch = model(img[:, :, y0:y1, x0:x1])
            ox, oy = (x - x0) * 4, (y - y0) * 4
            out[:, :, y * 4:(y + th) * 4, x * 4:(x + tw) * 4] = patch[:, :, oy:oy + th * 4, ox:ox + tw * 4]
    return out

gpu = int(sys.argv[1]); frames_dir, out_dir, weights, list_file = sys.argv[2:6]
torch.cuda.set_device(gpu)
dev = f"cuda:{gpu}"
model = RRDBNet().to(dev).half().eval()
sd = torch.load(weights, map_location="cpu")
sd = sd.get("params_ema") or sd.get("params") or sd
model.load_state_dict(sd, strict=True)
idxs = [int(l) for l in pathlib.Path(list_file).read_text().split()]
tiled = False
t0 = time.time(); done = 0
for i in idxs:
    src = pathlib.Path(frames_dir) / f"{i:05d}.png"
    im = Image.open(src).convert("RGB")
    arr = np.asarray(im, dtype=np.float32) / 255.0
    ten = torch.from_numpy(arr).permute(2, 0, 1).unsqueeze(0).to(dev).half()
    with torch.no_grad():
        try:
            out = model(ten) if not tiled else tile_forward(model, ten)
        except torch.cuda.OutOfMemoryError:
            torch.cuda.empty_cache(); tiled = True
            out = tile_forward(model, ten)
    out = out.float().clamp(0, 1).squeeze(0).permute(1, 2, 0).cpu().numpy()
    Image.fromarray((out * 255).round().astype(np.uint8)).save(
        pathlib.Path(out_dir) / f"{i:05d}.jpg", quality=92)
    done += 1
    if done == 1 or done % 30 == 0:
        print(f"gpu{gpu}: {done}/{len(idxs)} frames, {time.time()-t0:.0f}s, tiled={tiled}", flush=True)
rep = {"gpu": gpu, "frames": done, "seconds": round(time.time() - t0, 1), "tiled": tiled}
pathlib.Path(out_dir).joinpath(pathlib.Path(list_file).stem + ".json").write_text(json.dumps(rep))
print("WORKER DONE", rep, flush=True)
'''

def probe_fps(video_path, default="24"):
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=avg_frame_rate,r_frame_rate",
             "-of", "json", video_path],
            capture_output=True, text=True, timeout=15,
        )
        s = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
        for key in ("avg_frame_rate", "r_frame_rate"):
            val = s.get(key) or ""
            if "/" in val:
                num, den = val.split("/", 1)
                if float(den) > 0 and float(num) > 0:
                    return val
            elif val and float(val) > 0:
                return val
    except Exception:
        pass
    return default


summary = {"targets": []}
TARGETS = ["clip2"]  # stems to process this run
t_all = time.time()

wpath = "/tmp/RealESRGAN_x4plus.pth"
if not pathlib.Path(wpath).exists() or pathlib.Path(wpath).stat().st_size < 10_000_000:
    r = subprocess.run(
        ["wget", "-q", "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.1.0/RealESRGAN_x4plus.pth", "-O", wpath],
        check=True,
    )
    summary["weights_dl_rc"] = r.returncode
summary["weights_mb"] = round(pathlib.Path(wpath).stat().st_size / 1e6, 1)

import torch
ngpu = torch.cuda.device_count()
summary["gpu_count"] = ngpu
summary["gpus"] = [torch.cuda.get_device_name(i) for i in range(ngpu)]
pathlib.Path("/tmp/worker.py").write_text(WORKER)

all_mp4 = sorted(glob.glob("/kaggle/input/**/*.mp4", recursive=True))
print("inputs found:", all_mp4, flush=True)

for video in all_mp4:
    stem = pathlib.Path(video).stem
    if TARGETS and stem not in TARGETS:
        print("skip", stem, flush=True)
        continue
    vsum = {"input": video}
    t_v = time.time()
    fps = probe_fps(video)
    vsum["fps"] = fps
    frames_dir = pathlib.Path(f"/tmp/frames_{stem}")
    out_dir = pathlib.Path(f"/tmp/frames4k_{stem}")
    shutil.rmtree(frames_dir, ignore_errors=True)
    shutil.rmtree(out_dir, ignore_errors=True)
    frames_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"[kaggle] ekstrak frame {stem} ({fps} fps)...", flush=True)
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", video, "-vsync", "0", str(frames_dir / "%05d.png")], check=True)
    frames = sorted(frames_dir.glob("*.png"))
    n = len(frames)
    vsum["frames"] = n
    print(f"[kaggle] {n} frame diekstrak, mulai upscale di {ngpu} GPU...", flush=True)
    lists = []
    for g in range(ngpu):
        idxs = [i + 1 for i in range(n) if i % ngpu == g]
        lf = f"/tmp/list_{stem}_{g}.txt"
        pathlib.Path(lf).write_text("\n".join(str(i) for i in idxs))
        lists.append(lf)
    t_up = time.time()
    procs = []
    for g in range(ngpu):
        env = dict(os.environ); env["CUDA_VISIBLE_DEVICES"] = str(g)
        pr = subprocess.Popen([sys.executable, "/tmp/worker.py", "0", str(frames_dir), str(out_dir), wpath, lists[g]],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        procs.append((g, pr))

    def _pump_worker(proc):
        if proc.stdout is None:
            proc.wait()
            return
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                print(line, flush=True)
        proc.wait()

    threads = []
    for g, pr in procs:
        th = threading.Thread(target=_pump_worker, args=(pr,), daemon=True)
        th.start()
        threads.append((g, pr, th))
    for g, pr, th in threads:
        th.join()
        print(f"--- {stem} worker gpu{g} rc={pr.returncode} ---", flush=True)
        vsum[f"worker{g}_rc"] = pr.returncode
    vsum["upscale_seconds"] = round(time.time() - t_up, 1)
    vsum["workers"] = [json.loads((out_dir / f"list_{stem}_{g}.json").read_text()) for g in range(ngpu) if (out_dir / f"list_{stem}_{g}.json").exists()]
    done_frames = len(list(out_dir.glob("*.jpg")))
    vsum["upscaled_frames"] = done_frames
    print(f"[kaggle] encode 4K mp4 ({done_frames}/{n} frame)...", flush=True)
    mid = out_dir / f"{max(1, n // 2):05d}.jpg"
    if mid.exists():
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(mid), "-vf", "scale=3840:2160:flags=lanczos", f"/kaggle/working/sample_{stem}_4k.png"], check=False)
    final = f"/kaggle/working/upscaled_{stem}.mp4"
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", fps, "-i", str(out_dir / "%05d.jpg"),
                        "-i", video, "-map", "0:v", "-map", "1:a?", "-vf", "scale=3840:2160:flags=lanczos",
                        "-c:v", "libx264", "-crf", "16", "-preset", "medium", "-pix_fmt", "yuv420p",
                        "-c:a", "copy", "-shortest", final], capture_output=True, text=True)
    vsum["ffmpeg_rc"] = r.returncode
    vsum["ffmpeg_err"] = r.stderr[-400:] if r.returncode else None
    if pathlib.Path(final).exists():
        vsum["output_mb"] = round(pathlib.Path(final).stat().st_size / 1e6, 1)
    vsum["ok"] = bool(vsum.get("output_mb")) and done_frames == n
    vsum["seconds"] = round(time.time() - t_v, 1)
    summary["targets"].append(vsum)
    print("VIDEO DONE:", json.dumps(vsum, default=str)[:500], flush=True)

summary["ok"] = all(v.get("ok") for v in summary["targets"]) and len(summary["targets"]) > 0
summary["total_seconds"] = round(time.time() - t_all, 1)
pathlib.Path("/kaggle/working/summary.json").write_text(json.dumps(summary, indent=1, default=str))
print("SUMMARY:", json.dumps(summary, default=str)[:800], flush=True)
