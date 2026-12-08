"""Unit tests for Kaggle upscale pipeline, API path guard, and kernel script."""
import ast
import asyncio
import json
import os
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from fastapi import HTTPException

from api import jobs as api_jobs
from api import kaggle_upscale as api_kaggle
from core import jobs as core_jobs
from core import kaggle_upscale as core_kaggle


class _FakeCtx:
    def __init__(self, workdir: str, record: dict):
        self.workdir = workdir
        self.record = record
        self.proc = None
        self.cancel_event = asyncio.Event()
        self.logs: list[str] = []
        self.events: list[dict] = []
        self.progress: int = 0
        self.saves: int = 0

    def log(self, msg: str, **extra) -> None:
        self.logs.append(msg)
        self.events.append({"log": msg, **extra})

    def emit(self, ev: dict, force_save: bool = False) -> None:
        self.events.append(ev)

    def set_progress(self, pct: int) -> None:
        self.progress = pct
        self.record["progress"] = pct

    def save(self) -> None:
        self.saves += 1


class KaggleStatusTests(unittest.TestCase):
    def test_kaggle_cli_finds_executable_beside_sys_executable(self):
        tmp = tempfile.mkdtemp()
        try:
            py_exe = os.path.join(tmp, "python.exe")
            cli_exe = os.path.join(tmp, "kaggle.exe")
            with open(py_exe, "wb") as f:
                f.write(b"")
            with open(cli_exe, "wb") as f:
                f.write(b"")
            with patch.dict(os.environ, {"KAGGLE_CLI": ""}), \
                 patch.object(sys, "executable", py_exe):
                self.assertEqual(core_kaggle.kaggle_cli(), cli_exe)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_status_cli_missing(self):
        with patch.object(core_kaggle, "kaggle_cli", return_value=None):
            st = core_kaggle.kaggle_status()
        self.assertFalse(st["cli_found"])
        self.assertIn("tidak ditemukan", st["error"])

    def test_status_token_missing(self):
        with patch.object(core_kaggle, "kaggle_cli", return_value="/usr/bin/kaggle"), \
             patch.object(core_kaggle, "_run_cli_sync", return_value=(0, "Kaggle CLI 1.7.4", "")), \
             patch.object(core_kaggle, "token_set", return_value=False):
            st = core_kaggle.kaggle_status()
        self.assertTrue(st["cli_found"])
        self.assertEqual(st["cli_version"], "1.7.4")
        self.assertFalse(st["token_set"])
        self.assertIn("KAGGLE_API_TOKEN", st["error"])

    def test_status_auth_error_surfaced(self):
        def fake_cli(args, timeout=60):
            if args == ["--version"]:
                return 0, "Kaggle CLI 1.7.4", ""
            return 1, "", "401 Unauthorized"

        with patch.object(core_kaggle, "kaggle_cli", return_value="/usr/bin/kaggle"), \
             patch.object(core_kaggle, "token_set", return_value=True), \
             patch.object(core_kaggle, "current_kaggle_username", return_value=None), \
             patch.object(core_kaggle, "_run_cli_sync", side_effect=fake_cli):
            st = core_kaggle.kaggle_status()
        self.assertIn("Autentikasi Kaggle gagal", st["error"])

    def test_status_ready_and_complete(self):
        def fake_cli(args, timeout=60):
            if args == ["--version"]:
                return 0, "Kaggle CLI 1.7.4", ""
            if args[:2] == ["kernels", "status"]:
                return 0, 'thehanifz/video-upscale-test has status "KernelWorkerStatus.COMPLETE"', ""
            if args[:2] == ["datasets", "status"]:
                return 0, "ready", ""
            return 1, "", ""

        fake_quota = {"used_hours": 2.5, "total_hours": 30.0, "remaining_hours": 27.5, "refresh_at": None}
        with patch.object(core_kaggle, "kaggle_cli", return_value="/usr/bin/kaggle"), \
             patch.object(core_kaggle, "token_set", return_value=True), \
             patch.object(core_kaggle, "current_kaggle_username", return_value="thehanifz"), \
             patch.object(core_kaggle, "_run_cli_sync", side_effect=fake_cli), \
             patch.object(core_kaggle, "_gpu_quota_info", return_value=fake_quota):
            st = core_kaggle.kaggle_status()
        self.assertIsNone(st["error"])
        self.assertTrue(st["ready"])
        self.assertEqual(st["owner"], "thehanifz")
        self.assertEqual(st["kernel_status"], "COMPLETE")
        self.assertEqual(st["dataset_status"], "ready")
        self.assertEqual(st["gpu_quota"], fake_quota)

    def test_status_new_account_ready_before_first_create(self):
        def fake_cli(args, timeout=60):
            if args == ["--version"]:
                return 0, "Kaggle CLI 2.2.5", ""
            if args[:2] == ["kernels", "status"]:
                return 1, "", "Cannot access kernel 'userbaru/video-upscale-test'"
            if args[:2] == ["datasets", "status"]:
                return 1, "", "404 Not Found"
            return 1, "", ""

        with patch.dict(os.environ, {"KAGGLE_DATASET": "", "KAGGLE_KERNEL": "", "KAGGLE_USERNAME": ""}), \
             patch.object(core_kaggle, "kaggle_cli", return_value="/usr/bin/kaggle"), \
             patch.object(core_kaggle, "token_set", return_value=True), \
             patch.object(core_kaggle, "current_kaggle_username", return_value="userbaru"), \
             patch.object(core_kaggle, "_run_cli_sync", side_effect=fake_cli), \
             patch.object(core_kaggle, "_gpu_quota_info", return_value=None):
            st = core_kaggle.kaggle_status()

        self.assertIsNone(st["error"])
        self.assertTrue(st["ready"])
        self.assertEqual(st["owner"], "userbaru")
        self.assertEqual(st["dataset"], "userbaru/upscale-test-videos")
        self.assertEqual(st["kernel"], "userbaru/video-upscale-test")
        self.assertIn("belum dibuat", st["dataset_status"])
        self.assertIn("belum dibuat", st["kernel_status"])

    def test_resolve_targets_dynamic_and_override(self):
        with patch.dict(os.environ, {"KAGGLE_DATASET": "", "KAGGLE_KERNEL": "", "KAGGLE_USERNAME": ""}), \
             patch.object(core_kaggle, "current_kaggle_username", return_value="akunlain"):
            self.assertEqual(
                core_kaggle.resolve_kaggle_targets(),
                ("akunlain", "akunlain/upscale-test-videos", "akunlain/video-upscale-test"),
            )
        with patch.dict(os.environ, {
            "KAGGLE_USERNAME": "",
            "KAGGLE_DATASET": "tim/ds-custom",
            "KAGGLE_KERNEL": "tim/kn-custom",
        }), patch.object(core_kaggle, "current_kaggle_username", return_value="akunlain"):
            self.assertEqual(
                core_kaggle.resolve_kaggle_targets(),
                ("tim", "tim/ds-custom", "tim/kn-custom"),
            )


class PlanKaggleUpscaleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.video = os.path.join(self.tmp, "clip.mp4")
        with open(self.video, "wb") as f:
            f.write(b"fake")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_rejects_long_clip(self):
        with patch.object(core_jobs, "list_job_records", return_value=[]), \
             patch.object(core_kaggle, "kaggle_cli", return_value="/usr/bin/kaggle"), \
             patch.object(core_kaggle, "token_set", return_value=True), \
             patch.object(core_kaggle, "probe_full", return_value={
                 "width": 1280, "height": 720, "fps": 30.0, "duration": 45.0,
                 "has_audio": True, "has_video": True,
             }):
            with self.assertRaises(ValueError) as ctx:
                core_kaggle.plan_kaggle_upscale(
                    {"input_path": self.video}, os.path.join(self.tmp, "job_new")
                )
        self.assertIn("terlalu panjang", str(ctx.exception))

    def test_rejects_concurrent_kaggle_job(self):
        existing = [{"id": "job_old", "type": "kaggle-upscale", "status": "running"}]
        with patch.object(core_jobs, "list_job_records", return_value=existing):
            with self.assertRaises(ValueError) as ctx:
                core_kaggle.plan_kaggle_upscale(
                    {"input_path": self.video}, os.path.join(self.tmp, "job_new")
                )
        self.assertIn("job_old", str(ctx.exception))

    def test_allows_self_queued_record_and_builds_plan(self):
        existing = [{"id": "job_self", "type": "kaggle-upscale", "status": "queued"}]
        with patch.object(core_jobs, "list_job_records", return_value=existing), \
             patch.object(core_kaggle, "kaggle_cli", return_value="/usr/bin/kaggle"), \
             patch.object(core_kaggle, "token_set", return_value=True), \
             patch.object(core_kaggle, "probe_full", return_value={
                 "width": 1280, "height": 720, "fps": 30.0, "duration": 10.0,
                 "has_audio": True, "has_video": True,
             }):
            plan = core_kaggle.plan_kaggle_upscale(
                {"input_path": self.video}, os.path.join(self.tmp, "job_self")
            )
        self.assertEqual(plan["output_path"], os.path.join(self.tmp, "upscaled_clip.mp4"))
        self.assertEqual(plan["src_fps"], 30.0)


class RunKaggleUpscaleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.input_path = os.path.join(self.tmp, "rain.mp4")
        self.output_path = os.path.join(self.tmp, "upscaled_rain.mp4")
        with open(self.input_path, "wb") as f:
            f.write(b"src")
        self.workdir = os.path.join(self.tmp, "work")
        os.makedirs(self.workdir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _base_plan(self, **extra):
        plan = {
            "input_path": self.input_path,
            "output_path": self.output_path,
            "src_width": 1280,
            "src_height": 720,
            "src_fps": 30.0,
            "src_duration": 10.0,
            "src_has_audio": True,
            "segments_total": 0,
        }
        plan.update(extra)
        return plan

    def test_full_run_and_checkpoints(self):
        calls = []

        async def fake_cli(ctx, args, timeout=300):
            calls.append(args[:2])
            if args[:2] == ["datasets", "files"]:
                if len([c for c in calls if c == ["datasets", "files"]]) == 1:
                    return 0, "clip1.mp4\n", ""
                return 0, "clip2.mp4\n", ""
            if args[:2] == ["datasets", "metadata"]:
                stage_dir = args[args.index("-p") + 1]
                with open(os.path.join(stage_dir, "dataset-metadata.json"), "w", encoding="utf-8") as f:
                    json.dump({"info": {"title": "Upscale Test Videos", "ownerUser": "thehanifz", "datasetSlug": "upscale-test-videos"}}, f)
                return 0, "", ""
            if args[:2] == ["datasets", "version"]:
                return 0, "ok", ""
            if args[:2] == ["datasets", "status"]:
                return 0, "ready", ""
            if args[:2] == ["kernels", "push"]:
                return 0, "pushed", ""
            if args[:2] == ["kernels", "list"]:
                return 0, "thehanifz/video-upscale-test", ""
            if args[:2] == ["kernels", "status"]:
                return 0, "KernelWorkerStatus.COMPLETE", ""
            if args[:2] == ["kernels", "output"]:
                outdir = args[args.index("-p") + 1]
                with open(os.path.join(outdir, "summary.json"), "w", encoding="utf-8") as f:
                    json.dump({
                        "ok": True,
                        "total_seconds": 100.0,
                        "targets": [{
                            "input": "/kaggle/input/upscale-test-videos/clip2.mp4",
                            "ok": True,
                            "frames": 300,
                            "upscaled_frames": 300,
                            "worker0_rc": 0,
                            "upscale_seconds": 80.0,
                            "output_mb": 12.3,
                        }],
                    }, f)
                with open(os.path.join(outdir, "upscaled_clip2.mp4"), "wb") as f:
                    f.write(b"4k-video")
                return 0, "downloaded", ""
            return 1, "", "unexpected"

        plan = self._base_plan()
        record = {"id": "job_1", "plan": plan}
        ctx = _FakeCtx(self.workdir, record)
        probe_out = {"width": 3840, "height": 2160, "fps": 30.0, "duration": 10.0, "has_audio": True, "has_video": True}

        with patch.object(core_kaggle, "_cli", side_effect=fake_cli), \
             patch.object(core_kaggle, "probe_full", return_value=probe_out):
            res = asyncio.run(core_kaggle.run_kaggle_upscale(ctx, record))

        self.assertEqual(res, self.output_path)
        self.assertTrue(os.path.exists(self.output_path))
        self.assertEqual(plan["stem"], "clip2")
        self.assertTrue(plan["dataset_ready"])
        self.assertTrue(plan["kernel_pushed"])
        self.assertTrue(plan["kernel_complete"])
        self.assertTrue(plan["output_downloaded"])

    def test_resume_after_kernel_pushed_skips_upload_and_push(self):
        calls = []

        async def fake_cli(ctx, args, timeout=300):
            calls.append(args[:2])
            if args[:2] == ["kernels", "status"]:
                return 0, "KernelWorkerStatus.COMPLETE", ""
            if args[:2] == ["kernels", "output"]:
                outdir = args[args.index("-p") + 1]
                with open(os.path.join(outdir, "summary.json"), "w", encoding="utf-8") as f:
                    json.dump({
                        "ok": True,
                        "targets": [{
                            "input": "/kaggle/input/upscale-test-videos/clip5.mp4",
                            "ok": True,
                            "frames": 10,
                            "upscaled_frames": 10,
                        }],
                    }, f)
                with open(os.path.join(outdir, "upscaled_clip5.mp4"), "wb") as f:
                    f.write(b"4k")
                return 0, "", ""
            return 1, "", "should not be called"

        plan = self._base_plan(stem="clip5", dataset_ready=True, kernel_pushed=True)
        record = {"id": "job_resume", "plan": plan}
        ctx = _FakeCtx(self.workdir, record)
        probe_out = {"width": 3840, "height": 2160, "fps": 30.0, "duration": 10.0, "has_audio": True, "has_video": True}

        with patch.object(core_kaggle, "_cli", side_effect=fake_cli), \
             patch.object(core_kaggle, "probe_full", return_value=probe_out):
            asyncio.run(core_kaggle.run_kaggle_upscale(ctx, record))

        self.assertEqual(calls, [["kernels", "status"], ["kernels", "output"]])

    def test_cli_paths_normalized_from_forward_slash_workdir(self):
        p_args = []
        files_calls = 0

        async def fake_cli(ctx, args, timeout=300):
            nonlocal files_calls
            if "-p" in args:
                p_args.append(args[args.index("-p") + 1])
            if args[:2] == ["datasets", "files"]:
                files_calls += 1
                return 0, ("clip1.mp4\n" if files_calls == 1 else "clip2.mp4\n"), ""
            if args[:2] == ["datasets", "metadata"]:
                stage_dir = args[args.index("-p") + 1]
                with open(os.path.join(stage_dir, "dataset-metadata.json"), "w", encoding="utf-8") as f:
                    json.dump({"info": {"title": "Upscale Test Videos"}}, f)
                return 0, "", ""
            if args[:2] == ["datasets", "version"]:
                return 0, "ok", ""
            if args[:2] == ["datasets", "status"]:
                return 0, "ready", ""
            if args[:2] == ["kernels", "push"]:
                return 0, "pushed", ""
            if args[:2] == ["kernels", "list"]:
                return 0, "thehanifz/video-upscale-test", ""
            if args[:2] == ["kernels", "status"]:
                return 0, "KernelWorkerStatus.COMPLETE", ""
            if args[:2] == ["kernels", "output"]:
                outdir = args[args.index("-p") + 1]
                with open(os.path.join(outdir, "summary.json"), "w", encoding="utf-8") as f:
                    json.dump({"ok": True, "targets": [{"input": "clip2.mp4", "ok": True, "frames": 1, "upscaled_frames": 1}]}, f)
                with open(os.path.join(outdir, "upscaled_clip2.mp4"), "wb") as f:
                    f.write(b"4k")
                return 0, "", ""
            return 1, "", ""

        slash_workdir = self.workdir.replace("\\", "/")
        plan = self._base_plan()
        record = {"id": "job_slash", "plan": plan}
        ctx = _FakeCtx(slash_workdir, record)
        probe_out = {"width": 3840, "height": 2160, "fps": 30.0, "duration": 10.0, "has_audio": True, "has_video": True}

        with patch.object(core_kaggle, "_cli", side_effect=fake_cli), \
             patch.object(core_kaggle, "probe_full", return_value=probe_out):
            asyncio.run(core_kaggle.run_kaggle_upscale(ctx, record))

        self.assertTrue(len(p_args) >= 4)
        for p in p_args:
            self.assertEqual(p, os.path.abspath(p))
            if os.name == "nt":
                self.assertNotIn("/", p)

    def test_new_account_auto_creates_dataset_and_dynamic_kernel_metadata(self):
        calls = []
        created_ds_meta = {}
        pushed_kernel_meta = {}
        files_calls = 0

        async def fake_cli(ctx, args, timeout=300):
            nonlocal files_calls
            calls.append(args[:3])
            if args[:2] == ["datasets", "files"]:
                files_calls += 1
                if files_calls == 1:
                    return 1, "", "404 Not Found"
                return 0, "clip1.mp4\n", ""
            if args[:2] == ["datasets", "status"]:
                if any(c[:2] == ["datasets", "create"] for c in calls):
                    return 0, "ready", ""
                return 1, "", "404 Not Found"
            if args[:2] == ["datasets", "create"]:
                stage_dir = args[args.index("-p") + 1]
                with open(os.path.join(stage_dir, "dataset-metadata.json"), encoding="utf-8") as f:
                    created_ds_meta.update(json.load(f))
                return 0, "created", ""
            if args[:2] == ["kernels", "push"]:
                kdir = args[args.index("-p") + 1]
                with open(os.path.join(kdir, "kernel-metadata.json"), encoding="utf-8") as f:
                    pushed_kernel_meta.update(json.load(f))
                return 0, "pushed", ""
            if args[:2] == ["kernels", "list"]:
                return 0, "userbaru/video-upscale-test", ""
            if args[:2] == ["kernels", "status"]:
                return 0, "KernelWorkerStatus.COMPLETE", ""
            if args[:2] == ["kernels", "output"]:
                outdir = args[args.index("-p") + 1]
                with open(os.path.join(outdir, "summary.json"), "w", encoding="utf-8") as f:
                    json.dump({"ok": True, "targets": [{"input": "clip1.mp4", "ok": True, "frames": 5, "upscaled_frames": 5}]}, f)
                with open(os.path.join(outdir, "upscaled_clip1.mp4"), "wb") as f:
                    f.write(b"4k")
                return 0, "", ""
            return 1, "", "unexpected"

        plan = self._base_plan(
            owner="userbaru",
            dataset="userbaru/upscale-test-videos",
            kernel="userbaru/video-upscale-test",
        )
        record = {"id": "job_newuser", "plan": plan}
        ctx = _FakeCtx(self.workdir, record)
        probe_out = {"width": 3840, "height": 2160, "fps": 30.0, "duration": 10.0, "has_audio": True, "has_video": True}

        with patch.object(core_kaggle, "_cli", side_effect=fake_cli), \
             patch.object(core_kaggle, "probe_full", return_value=probe_out):
            out = asyncio.run(core_kaggle.run_kaggle_upscale(ctx, record))

        self.assertEqual(out, self.output_path)
        self.assertEqual(plan["stem"], "clip1")
        self.assertEqual(created_ds_meta.get("id"), "userbaru/upscale-test-videos")
        self.assertEqual(pushed_kernel_meta.get("id"), "userbaru/video-upscale-test")
        self.assertEqual(pushed_kernel_meta.get("dataset_sources"), ["userbaru/upscale-test-videos"])
        self.assertTrue(any(c[:2] == ["datasets", "create"] for c in calls))
        self.assertFalse(any(c[:2] == ["datasets", "version"] for c in calls))

    def test_poll_streams_live_logs_and_heartbeat(self):
        polls = 0

        async def fake_cli(ctx, args, timeout=300):
            nonlocal polls
            polls += 1
            if polls < 3:
                return 0, "KernelWorkerStatus.RUNNING", ""
            return 0, "KernelWorkerStatus.COMPLETE", ""

        def fake_iter(kernel):
            yield {"data": "[kaggle] 300 frame diekstrak"}
            yield {"data": "gpu0: 150/300 frames, 10s, tiled=False"}

        record = {"id": "job_poll", "plan": {}}
        ctx = _FakeCtx(self.workdir, record)

        with patch.object(core_kaggle, "_cli", side_effect=fake_cli), \
             patch.object(core_kaggle, "_iter_kernel_logs", side_effect=fake_iter):
            asyncio.run(core_kaggle._poll_kernel_until_done(
                ctx, "thehanifz/video-upscale-test", poll_interval=0.05, heartbeat_interval=0.02
            ))

        self.assertTrue(any("gpu0: 150/300 frames" in l for l in ctx.logs))
        self.assertGreaterEqual(
            sum(1 for l in ctx.logs if "status kernel: RUNNING" in l),
            2,
        )
        self.assertGreaterEqual(ctx.progress, 57)  # 35 + int(45 * 0.5) == 57


class DownloadSecurityAndJobsTests(unittest.TestCase):
    def test_download_rejects_outside_paths(self):
        outside = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "server.py"))
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(api_kaggle.download_file(path=outside))
        self.assertEqual(ctx.exception.status_code, 403)

    def test_download_allows_media_file(self):
        media_dir = os.path.join(api_kaggle._REPO_ROOT, "media", "video")
        os.makedirs(media_dir, exist_ok=True)
        test_file = os.path.join(media_dir, "_test_kaggle_dl_tmp.mp4")
        try:
            with open(test_file, "wb") as f:
                f.write(b"dummy")
            resp = asyncio.run(api_kaggle.download_file(path=test_file))
            self.assertEqual(resp.filename, "_test_kaggle_dl_tmp.mp4")
        finally:
            if os.path.exists(test_file):
                os.remove(test_file)

    def test_job_type_label_registered(self):
        self.assertEqual(api_jobs.JOB_TYPE_LABELS.get("kaggle-upscale"), "Upscale Kaggle")

    def test_disconnect_cancels_active_kaggle_jobs(self):
        records = [
            {"id": "job_k1", "type": "kaggle-upscale", "status": "running"},
            {"id": "job_other", "type": "video-pipeline", "status": "running"},
            {"id": "job_k_done", "type": "kaggle-upscale", "status": "done"},
        ]
        cancelled_ids = []

        async def fake_cancel(job_id):
            cancelled_ids.append(job_id)
            return {"id": job_id, "status": "cancelled"}

        with patch.object(core_jobs, "list_job_records", return_value=records), \
             patch.object(core_jobs, "cancel_job", side_effect=fake_cancel):
            res = asyncio.run(api_kaggle.disconnect())

        self.assertTrue(res["ok"])
        self.assertEqual(res["cancelled_jobs"], ["job_k1"])
        self.assertEqual(cancelled_ids, ["job_k1"])


class KernelAssetTests(unittest.TestCase):
    def test_kernel_script_and_worker_syntax_and_probe_fps(self):
        script_path = os.path.join(
            os.path.dirname(__file__), "..", "assets", "kaggle", "upscale_test.py"
        )
        with open(script_path, encoding="utf-8") as f:
            src = f.read()

        tree = ast.parse(src)
        ns = {}
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "WORKER" for t in node.targets
            ):
                worker_code = ast.literal_eval(node.value)
                ast.parse(worker_code)
                ns["WORKER"] = worker_code
            elif isinstance(node, ast.FunctionDef) and node.name == "probe_fps":
                mod = ast.Module(body=[node], type_ignores=[])
                exec(compile(mod, script_path, "exec"), {"subprocess": MagicMock(), "json": json}, ns)

        self.assertIn("WORKER", ns)
        self.assertIn("probe_fps", ns)
        self.assertIn("TARGETS = [", src)

        fake_proc = SimpleNamespace(stdout=json.dumps({"streams": [{"avg_frame_rate": "30000/1001"}]}))
        ns["probe_fps"].__globals__["subprocess"].run.return_value = fake_proc
        self.assertEqual(ns["probe_fps"]("dummy.mp4"), "30000/1001")

    def test_tile_slice_bounds_for_720p(self):
        # Verify tile math matches 1280x720 without exceeding target tensor height 2880
        h, w, tile, pad = 720, 1280, 320, 12
        covered = []
        for y in range(0, h, tile):
            for x in range(0, w, tile):
                tw, th = min(tile, w - x), min(tile, h - y)
                x0, y0 = max(x - pad, 0), max(y - pad, 0)
                x1, y1 = min(x + tw + pad, w), min(y + th + pad, h)
                ox, oy = (x - x0) * 4, (y - y0) * 4
                self.assertLessEqual(oy + th * 4, (y1 - y0) * 4)
                self.assertLessEqual(ox + tw * 4, (x1 - x0) * 4)
                self.assertLessEqual((y + th) * 4, h * 4)
                self.assertLessEqual((x + tw) * 4, w * 4)
                covered.append((tw, th))
        self.assertIn((320, 80), covered)


if __name__ == "__main__":
    unittest.main()
