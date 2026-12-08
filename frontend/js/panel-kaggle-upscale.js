// ═══════════════════════════════════════════════════════════════
//  Panel: Upscale Kaggle (720p → 4K Real-ESRGAN via Kaggle)
// ═══════════════════════════════════════════════════════════════
import { setWorkspace } from './state.js';
import { browseVideo, probeFile } from './api.js';
import { toast, showFileInfo, consumeSSE } from './ui.js';

export function initKaggleUpscale() {
  const $ = id => document.getElementById(id);

  // ── Uji Koneksi & Putuskan ───────────────────────────────────
  const renderStatusLines = (box, lines, readyBadge = null) => {
    if (!box) return;
    box.innerHTML = '';
    if (readyBadge) {
      const head = document.createElement('div');
      head.style.fontWeight = '700';
      head.style.color = readyBadge.ok ? '#4ade80' : '#f87171';
      head.textContent = readyBadge.text;
      box.appendChild(head);
    }
    for (const text of lines) {
      const row = document.createElement('div');
      row.textContent = text;
      box.appendChild(row);
    }
  };

  $('kaggleStatusBtn')?.addEventListener('click', async () => {
    const btn = $('kaggleStatusBtn');
    const disBtn = $('kaggleDisconnectBtn');
    const box = $('kaggleStatusBox');
    if (btn) btn.disabled = true;
    if (box) {
      box.classList.remove('hidden');
      box.classList.add('visible');
      renderStatusLines(box, ['Memeriksa koneksi ke Kaggle…']);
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
        if (s.owner) lines.push(`✓ Akun Kaggle aktif: ${s.owner}`);
        const dsName = s.dataset || 'upscale-test-videos';
        const knName = s.kernel || 'video-upscale-test';
        const dsOk = s.dataset_status === 'ready' || (s.ready && !!s.dataset_status);
        lines.push(`${mark(dsOk)} Dataset ${dsName}: ${s.dataset_status || 'tidak terbaca'}`);
        lines.push(`${mark(!!s.kernel_status)} Kernel ${knName}: ${s.kernel_status || 'tidak terbaca'}`);
        if (s.gpu_quota) {
          lines.push(`ℹ Kuota GPU mingguan: sisa ${s.gpu_quota.remaining_hours} jam (terpakai ${s.gpu_quota.used_hours}/${s.gpu_quota.total_hours} jam)`);
        }
        if (s.kernel_status === 'RUNNING' || s.kernel_status === 'QUEUED') {
          lines.push('⚠ Ada run yang sedang berjalan/antre di kernel — upscale baru akan menunggu giliran kuota.');
        }
      }
      if (s.error) lines.push(`⚠ ${s.error}`);
      const badge = s.ready
        ? { ok: true, text: (s.kernel_status === 'RUNNING' || s.kernel_status === 'QUEUED') ? '⚠ Terhubung ke Kaggle (antre run bersama)' : '✓ Siap untuk Upscale ke 4K' }
        : { ok: false, text: '✗ Belum siap — periksa detail di bawah' };
      renderStatusLines(box, lines, badge);
      disBtn?.classList.remove('hidden');
    } catch (err) {
      renderStatusLines(box, ['✗ Gagal memeriksa: ' + err.message], { ok: false, text: '✗ Koneksi gagal' });
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  $('kaggleDisconnectBtn')?.addEventListener('click', async () => {
    const disBtn = $('kaggleDisconnectBtn');
    const box = $('kaggleStatusBox');
    if (disBtn) disBtn.disabled = true;
    try {
      const res = await fetch('/api/kaggle-upscale/disconnect', { method: 'POST' });
      const data = await res.json();
      if (box) {
        box.classList.remove('visible');
        box.classList.add('hidden');
        box.innerHTML = '';
      }
      disBtn?.classList.add('hidden');
      const cancelled = data.cancelled_jobs?.length || 0;
      toast(
        cancelled
          ? `Koneksi Kaggle diputus & ${cancelled} job aktif dibatalkan`
          : 'Status koneksi Kaggle diputus',
        'info'
      );
    } catch (err) {
      toast('Gagal memutus koneksi: ' + err.message, 'error');
    } finally {
      if (disBtn) disBtn.disabled = false;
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
      const { ok, error, finalData } = await consumeSSE(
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
        toast(error || 'Upscale Kaggle gagal — lihat log', 'error');
      }
    } catch (err) {
      toast('Error: ' + err.message, 'error');
    } finally {
      $('kaggleProcess').disabled = false;
    }
  });
}
