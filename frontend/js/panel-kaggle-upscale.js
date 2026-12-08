// ═══════════════════════════════════════════════════════════════
//  Panel: Upscale Kaggle (720p → 4K Real-ESRGAN via Kaggle)
// ═══════════════════════════════════════════════════════════════
import { setWorkspace } from './state.js';
import { browseVideo, probeFile } from './api.js';
import { toast, showFileInfo, consumeSSE } from './ui.js';

export function initKaggleUpscale() {
  const $ = id => document.getElementById(id);

  // ── Uji Koneksi ──────────────────────────────────────────────
  $('kaggleStatusBtn')?.addEventListener('click', async () => {
    const box = $('kaggleStatusBox');
    if (box) {
      box.classList.remove('hidden');
      box.innerHTML = 'Memeriksa koneksi ke Kaggle…';
    }
    try {
      const res = await fetch('/api/kaggle-upscale/status');
      const s = await res.json();
      const mark = ok => ok ? '✓' : '✗';
      const lines = [
        `${mark(s.cli_found)} Kaggle CLI${s.cli_version ? ' ' + s.cli_version : ''}${s.cli_found ? '' : ' — tidak ditemukan'}`,
        `${mark(s.token_set)} Token API ${s.token_set ? 'terpasang di environment server' : 'BELUM terpasang di environment server'}`,
      ];
      if (s.token_set) {
        lines.push(`${mark(s.dataset_status === 'ready')} Dataset thehanifz/upscale-test-videos: ${s.dataset_status || 'tidak terbaca'}`);
        lines.push(`${mark(!!s.kernel_status)} Kernel thehanifz/video-upscale-test: ${s.kernel_status || 'tidak terbaca'}`);
        if (s.kernel_status === 'RUNNING' || s.kernel_status === 'QUEUED') {
          lines.push('⚠ Ada run yang sedang berjalan/antre di kernel bersama — upscale baru akan menunggu giliran kuota.');
        }
      }
      if (s.error) lines.push(`⚠ ${s.error}`);
      if (box) box.innerHTML = lines.join('<br>');
    } catch (err) {
      if (box) box.innerHTML = '✗ Gagal memeriksa: ' + err.message;
    }
  });

  // ── Pilih file ───────────────────────────────────────────────
  $('kaggleBrowse')?.addEventListener('click', async () => {
    try {
      const path = await browseVideo();
      if (!path) return;
      $('kaggleInput').value = path;
      setWorkspace(path);

      const info = await probeFile(path);
      if (info.error) {
        toast(info.error, 'error');
        return;
      }
      showFileInfo('kaggleInfo', info, path);
      if (info.duration > 31) {
        toast('Klip ini lebih dari 31 detik — pipa Kaggle hanya untuk klip pendek (maks ~30 detik)', 'error');
      }
      const norm = path.replace(/\\/g, '/');
      const slash = norm.lastIndexOf('/');
      const dir = slash !== -1 ? norm.substring(0, slash + 1) : '';
      const file = slash !== -1 ? norm.substring(slash + 1) : norm;
      const stem = file.includes('.') ? file.substring(0, file.lastIndexOf('.')) : file;
      $('kaggleOutput').value = dir + 'upscaled_' + stem + '.mp4';
    } catch (err) {
      toast('Error: ' + err.message, 'error');
    }
  });

  // ── Mulai upscale ────────────────────────────────────────────
  $('kaggleProcess')?.addEventListener('click', async () => {
    const input = $('kaggleInput').value.trim();
    if (!input) {
      toast('Pilih file video dulu', 'error');
      return;
    }
    $('kaggleProcess').disabled = true;
    $('kaggleDownloadBtn')?.classList.add('hidden');
    try {
      const { ok, finalData } = await consumeSSE(
        '/api/kaggle-upscale/render',
        { input_path: input },
        'kaggleLog',
        'kaggleProgressWrap',
        'kaggleProgressFill',
        'kaggleProgressLabel'
      );
      if (ok && finalData?.output) {
        toast('Upscale Kaggle selesai!', 'success');
        const dlBtn = $('kaggleDownloadBtn');
        if (dlBtn) {
          dlBtn.href = `/api/kaggle-upscale/download?path=${encodeURIComponent(finalData.output)}`;
          dlBtn.classList.remove('hidden');
        }
      } else {
        toast('Upscale Kaggle gagal — lihat log', 'error');
      }
    } catch (err) {
      toast('Error: ' + err.message, 'error');
    } finally {
      $('kaggleProcess').disabled = false;
    }
  });
}
