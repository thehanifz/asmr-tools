// ═══════════════════════════════════════════════
//  UI helpers — toast, log, progress, file-info
// ═══════════════════════════════════════════════

// ── Toast ────────────────────────────────────────
export function toast(msg, type = "info", duration = 3500) {
  const container = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => el.remove(), duration);
}

// ── Log box ──────────────────────────────────────
export function logAppend(logId, text, cls = "") {
  const box = document.getElementById(logId);
  if (!box) return;
  box.classList.add("visible");
  const line = document.createElement("div");
  line.className = "log-line" + (cls ? " " + cls : "");
  line.textContent = text;
  box.appendChild(line);
  box.scrollTop = box.scrollHeight;
}

export function logClear(logId) {
  const box = document.getElementById(logId);
  if (box) { box.innerHTML = ""; box.classList.remove("visible"); }
}

// ── Progress ─────────────────────────────────────
export function progressShow(wrapId, fillId, labelId, label = "", indeterminate = true) {
  const wrap = document.getElementById(wrapId);
  const fill = document.getElementById(fillId);
  const lbl  = document.getElementById(labelId);
  if (wrap) wrap.classList.add("visible");
  if (fill) {
    if (indeterminate) fill.classList.add("indeterminate");
    else { fill.classList.remove("indeterminate"); fill.style.width = "0%"; }
  }
  if (lbl) lbl.textContent = label;
}

export function progressDone(wrapId, fillId, labelId, label = "Selesai") {
  const fill = document.getElementById(fillId);
  const lbl  = document.getElementById(labelId);
  if (fill) { fill.classList.remove("indeterminate"); fill.style.width = "100%"; }
  if (lbl) lbl.textContent = label;
}

export function progressHide(wrapId) {
  const wrap = document.getElementById(wrapId);
  if (wrap) wrap.classList.remove("visible");
}

// ── File info badge ──────────────────────────────
export function showFileInfo(infoId, info, path = "") {
  const el = document.getElementById(infoId);
  if (!el) return;
  const parts = [];
  if (info.filename)     parts.push(info.filename);
  if (info.duration_str) parts.push(`⏱ ${info.duration_str}`);
  if (info.resolution)   parts.push(`🖥 ${info.resolution}`);
  if (info.fps)          parts.push(`${info.fps}fps`);
  if (info.size_str)     parts.push(`💾 ${info.size_str}`);
  if (info.bitrate_str)  parts.push(info.bitrate_str);
  if (info.audio_codec)  parts.push(`🎵 ${info.audio_codec}`);
  if (info.sample_rate)  parts.push(`${info.sample_rate}Hz`);

  el.innerHTML = parts.map(p =>
    `<span>${p}</span>`
  ).join(" · ");
  el.classList.add("visible");

  // Preview player di bawah info berkas. Stream endpoint hanya
  // melayani berkas di folder media/, jadi path di luar itu aman
  // (server menolaknya) — player cukup tidak akan bisa memutar.
  if (path && (info.has_video || info.has_audio)) {
    const src = `/api/library/preview?path=${encodeURIComponent(path)}`;
    const wrap = document.createElement("div");
    wrap.style.cssText = "flex-basis:100%;width:100%;margin-top:8px;";
    if (info.has_video) {
      wrap.innerHTML = `<video controls preload="metadata" playsinline src="${src}" style="width:100%;max-height:320px;border-radius:8px;background:#000;"></video>`;
    } else {
      wrap.innerHTML = `<audio controls preload="metadata" src="${src}" style="width:100%;"></audio>`;
    }
    el.appendChild(wrap);
  }
}

// ── SSE stream consumer ──────────────────────────
/**
 * Consume an SSE endpoint and pipe logs to a log box.
 * Returns a Promise<{ok, finalData}>.
 */
export function consumeSSE(url, payload, logId, progressWrapId, progressFillId, progressLabelId) {
  return new Promise((resolve) => {
    logClear(logId);
    progressShow(progressWrapId, progressFillId, progressLabelId, "Memproses...");

    fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).then(async res => {
      if (!res.ok) {
        let msg = `HTTP ${res.status}`;
        try {
          const errBody = await res.json();
          if (errBody?.error) msg = errBody.error;
        } catch {}
        logAppend(logId, `✗ ${msg}`, "error");
        progressDone(progressWrapId, progressFillId, progressLabelId, "Error");
        resolve({ ok: false, error: msg, finalData: null });
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finalData = null;
      let settled = false;
      const doneResolve = (val) => {
        if (settled) return;
        settled = true;
        resolve(val);
      };

      function read() {
        reader.read().then(({ done, value }) => {
          if (done) {
            if (!settled) {
              progressDone(progressWrapId, progressFillId, progressLabelId);
              doneResolve({ ok: true, finalData });
            }
            return;
          }
          buffer += decoder.decode(value, { stream: true });
          const parts = buffer.split("\n\n");
          buffer = parts.pop();
          for (const part of parts) {
            if (!part.startsWith("data: ")) continue;
            try {
              const data = JSON.parse(part.slice(6));
              if (typeof data.progress === "number" && data.status !== "error") {
                const fill = document.getElementById(progressFillId);
                const lbl = document.getElementById(progressLabelId);
                const pct = Math.max(0, Math.min(100, Math.round(data.progress)));
                if (fill) {
                  fill.classList.remove("indeterminate");
                  fill.style.width = `${pct}%`;
                }
                if (lbl) lbl.textContent = `Memproses... ${pct}%`;
              }
              if (data.status === "error") {
                const errMsg = data.log || `Error (code ${data.code})`;
                logAppend(logId, data.log ? data.log : `✗ Error (code ${data.code})`, "error");
                progressDone(progressWrapId, progressFillId, progressLabelId, "Error");
                doneResolve({ ok: false, error: errMsg, finalData: null });
                return;
              } else if (data.log) {
                logAppend(logId, data.log);
              } else if (data.status === "done" || data.status === "all_done") {
                // Event "done" penutup dari runner ffmpeg tidak membawa
                // output — jangan timpa finalData yang sudah berisi output
                // (pernah membuat panel melaporkan gagal padahal render
                // berhasil, mis. Loop B+A).
                if (!finalData || data.output) finalData = data;
                logAppend(logId, `✓ ${data.output || "Selesai"} ${data.final_size || data.output_size || ""}`, "done");
              } else if (data.type === "step_start") {
                logAppend(logId, `▶ ${data.label}`, "step");
              } else if (data.type === "step_done") {
                logAppend(logId, `✓ ${data.label} — ${data.elapsed} · ${data.output_size}`, "done");
              } else if (data.type === "done") {
                if (!finalData || data.output) finalData = data;
                logAppend(logId, `✓ ${data.output} · ${data.size} · ${data.elapsed}`, "done");
              }
            } catch {}
          }
          read();
        });
      }
      read();
    }).catch(err => {
      logAppend(logId, `✗ ${err.message}`, "error");
      resolve({ ok: false, error: err.message, finalData: null });
    });
  });
}
