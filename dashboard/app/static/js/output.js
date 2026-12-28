// Output page (templates/output.html). Framing = /api/zoom/clean-broadcast (policy preserve=Auto, fit=Fit, fill=Fill;
// background blur/dark/black); quality = /api/output/preset. Nothing here starts, stops or restarts the stream; when the
// live encoder is behind, "Restart stream to apply" uses restartEncoder() (app.js: confirmation + one-time grant).
(function () {
  "use strict";
  const root = document.querySelector("[data-out-root]");
  if (!root) return;
  const $ = (s) => root.querySelector(s);
  const $$ = (s) => Array.from(root.querySelectorAll(s));
  const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const say = (m, k) => { if (typeof toast === "function") toast(m, k); };
  let last = null;
  let busy = false;

  function fact(k, v) { const el = root.querySelector(`[data-out-fact="${k}"]`); if (el) el.textContent = v; }

  function render(s, extraWarn) {
    last = s;
    const p = s.plan || null;
    const prefs = s.prefs || {};
    $$("[data-out-mode]").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.outMode === (prefs.policy || "preserve"))));
    $$("[data-out-bg]").forEach((b) => b.classList.toggle("is-active", b.dataset.outBg === (prefs.background || "blur")));
    const st = s.settings || {};
    $$("[data-out-preset]").forEach((b) => {
      const pr = (s.output_presets || {})[b.dataset.outPreset] || {};
      const on = pr.RESOLUTION === st.RESOLUTION && String(pr.FPS) === String(st.FPS) && String(pr.VIDEO_BITRATE) === String(st.VIDEO_BITRATE) && pr.X264_PRESET === st.X264_PRESET;
      b.setAttribute("aria-checked", String(on));
    });
    const pill = root.querySelector("[data-out-state]");
    const state = !s.zoom_source ? "no-zoom" : !s.active ? "off" : (p && p.state) || "off";
    root.dataset.state = state;
    if (pill) pill.textContent = !s.zoom_source ? "Zoom source not active" : !s.active ? "Off (encoder uses the original framing)" : (p ? p.label : "—");
    $("[data-out-restore]").hidden = !(s.active || s.restore_available);
    $("[data-out-restart]").hidden = !(s.pending_restart && s.encoder_phase === "LIVE");
    $("[data-out-measure]").disabled = busy || !s.zoom_source;
    const enc = s.encoder || {};
    fact("encoder", `${String(s.encoder_phase || "—").toLowerCase()}${s.pending_restart ? " · restart needed to apply" : ""}`);
    fact("cpu", s.cpu_percent != null ? `${Math.round(s.cpu_percent)}%` : "—");
    fact("fps", enc.fps != null ? `${enc.fps} fps · ${enc.speed}x` : "not live");
    fact("drops", enc.fps != null ? `${enc.drop ?? 0} / ${enc.dup ?? 0}` : "—");
    fact("output", `${s.output || st.RESOLUTION || "—"} · ${st.FPS || "—"} fps · ${st.VIDEO_BITRATE || "—"} kbps · ${st.X264_PRESET || "—"}`);
    fact("display", s.display || "—");
    fact("content", p ? `${p.content_size} (${p.content_ratio}) at ${p.content.split(":").slice(0, 2).join(",")}` : "—");
    fact("scale", p ? (p.resampled ? `resampled ×${p.scale} (lanczos), once` : "1:1 pixels - no resampling") + ` · fill ${Math.max(...Object.values(p.bars))} px` : "—");
    $("[data-out-raw-size]").textContent = s.display || "";
    $("[data-out-final-size]").textContent = s.output || "";
    const items = [];
    if (extraWarn) items.push(extraWarn);
    if (s.pending_restart) items.push({ level: "warn", text: "The live stream still uses its previous framing/settings. Use “Restart stream to apply” (confirmation required) or they apply at the next Go Live." });
    ((p && p.warnings) || []).forEach((w) => items.push(w));
    $("[data-out-warnings]").innerHTML = items.map((w) => `<li class="cb-warn cb-warn-${esc(w.level)}">${w.html || esc(w.text)}</li>`).join("");
    const confirm = root.querySelector("[data-out-confirm-fill]");
    // While framing is off, "settings" would only remember the choice: confirming Fill must switch it on ("apply").
    if (confirm) confirm.addEventListener("click", () => send(last && last.active ? "settings" : "apply", { policy: "fill", confirm_crop: true }));
    drawOverlay(p);
    mcSync(s, p);
  }

  function drawOverlay(p) {
    const ov = $("[data-out-overlay]");
    ov.innerHTML = "";
    if (!p || !p.layout || !p.layout.size) return;
    const [W, H] = p.layout.size.split("x").map(Number);
    const b = p.layout.bands || {};
    const box = (x, y, w, h, cls, label) => {
      if (w <= 0 || h <= 0) return;
      const d = document.createElement("div");
      d.className = cls;
      Object.assign(d.style, { left: `${(x / W) * 100}%`, top: `${(y / H) * 100}%`, width: `${(w / W) * 100}%`, height: `${(h / H) * 100}%` });
      if (label) d.dataset.label = label;
      ov.appendChild(d);
    };
    if (p.verified && p.policy !== "fit") {
      box(0, 0, W, b.top || 0, "cb-ui", "removed");
      box(0, H - (b.bottom || 0), W, b.bottom || 0, "cb-ui", "removed");
      box(0, b.top || 0, b.left || 0, H - (b.top || 0) - (b.bottom || 0), "cb-ui");
      box(W - (b.right || 0), b.top || 0, b.right || 0, H - (b.top || 0) - (b.bottom || 0), "cb-ui");
    }
    const [x, y, w, h] = String(p.broadcast_box || p.content).split(":").map(Number);
    box(x, y, w, h, "cb-keep", "to YouTube");
  }

  function loadPreviews() {
    const t = Date.now();
    const raw = $("[data-out-raw]"), fin = $("[data-out-final]");
    raw.onload = () => { raw.hidden = false; };
    fin.onload = () => { fin.hidden = false; };
    raw.src = `/api/zoom/clean-broadcast/preview.jpg?view=screen&t=${t}`;
    fin.src = `/api/zoom/clean-broadcast/preview.jpg?view=output&t=${t}`;
    mcShot();
  }


  // ---- Manual crop: four edges in pixels of the captured screen; the same numbers drive handles, shading and inputs.
  const mc = { W: 1920, H: 1080, l: 0, r: 0, t: 0, b: 0, dirty: false, drag: null };
  const MIN_W = 160, MIN_H = 90;
  const stage = $("[data-mc-stage]");
  function mcShot() {
    const img = $("[data-mc-img]");
    if (!img) return;
    img.onload = () => { img.hidden = false; };
    img.src = `/api/zoom/clean-broadcast/preview.jpg?view=screen&t=${Date.now()}`;
  }
  function mcClamp() {
    mc.l = Math.max(0, Math.min(mc.l, mc.W - mc.r - MIN_W));
    mc.r = Math.max(0, Math.min(mc.r, mc.W - mc.l - MIN_W));
    mc.t = Math.max(0, Math.min(mc.t, mc.H - mc.b - MIN_H));
    mc.b = Math.max(0, Math.min(mc.b, mc.H - mc.t - MIN_H));
  }
  function mcDraw(fromInputs) {
    const pc = (v, total) => `${(v / total) * 100}%`;
    const box = $("[data-mc-box]");
    Object.assign(box.style, { left: pc(mc.l, mc.W), top: pc(mc.t, mc.H), right: pc(mc.r, mc.W), bottom: pc(mc.b, mc.H) });
    const sh = (k, css) => Object.assign($(`[data-mc-shade="${k}"]`).style, css);
    sh("t", { left: 0, right: 0, top: 0, height: pc(mc.t, mc.H) });
    sh("b", { left: 0, right: 0, bottom: 0, height: pc(mc.b, mc.H) });
    sh("l", { left: 0, top: pc(mc.t, mc.H), bottom: pc(mc.b, mc.H), width: pc(mc.l, mc.W) });
    sh("r", { right: 0, top: pc(mc.t, mc.H), bottom: pc(mc.b, mc.H), width: pc(mc.r, mc.W) });
    const w = mc.W - mc.l - mc.r, h = mc.H - mc.t - mc.b;
    $("[data-mc-badge]").textContent = `${w}×${h}`;
    $("[data-mc-result]").textContent = `${w}×${h} kept of ${mc.W}×${mc.H}`;
    if (!fromInputs) { $$("[data-mc-in]").forEach((i) => { i.value = mc[{ left: "l", right: "r", top: "t", bottom: "b" }[i.dataset.mcIn]]; }); }
  }
  function mcSync(s, p) {
    const m = String(s.display || "").match(/^(\d+)x(\d+)$/);
    if (m) { mc.W = +m[1]; mc.H = +m[2]; }
    if (!mc.dirty && !mc.drag) {
      const b = p && p.manual && p.layout && p.layout.bands;
      if (b) { mc.l = b.left | 0; mc.r = b.right | 0; mc.t = b.top | 0; mc.b = b.bottom | 0; }
      mcClamp(); mcDraw(false);
    }
  }
  function mcStart(ev, handle) {
    ev.preventDefault();
    const rect = stage.getBoundingClientRect();
    mc.drag = { handle, x: ev.clientX, y: ev.clientY, k: mc.W / rect.width, l: mc.l, r: mc.r, t: mc.t, b: mc.b };
    mc.dirty = true;
    ev.target.setPointerCapture && ev.target.setPointerCapture(ev.pointerId);
  }
  function mcMove(ev) {
    const d = mc.drag;
    if (!d) return;
    const dx = Math.round((ev.clientX - d.x) * d.k), dy = Math.round((ev.clientY - d.y) * d.k);
    const h = d.handle;
    if (h === "move") {
      const w = mc.W - d.l - d.r, hh = mc.H - d.t - d.b;
      const nl = Math.max(0, Math.min(d.l + dx, mc.W - w)), nt = Math.max(0, Math.min(d.t + dy, mc.H - hh));
      mc.l = nl; mc.r = mc.W - w - nl; mc.t = nt; mc.b = mc.H - hh - nt;
    } else {
      mc.l = h.includes("w") ? d.l + dx : d.l;
      mc.r = h.includes("e") ? d.r - dx : d.r;
      mc.t = h.includes("n") ? d.t + dy : d.t;
      mc.b = h.includes("s") ? d.b - dy : d.b;
      mcClamp();
    }
    mcDraw(false);
  }
  function mcEnd() { mc.drag = null; }
  if (stage) {
    $$("[data-mc-h]").forEach((el) => el.addEventListener("pointerdown", (ev) => { ev.stopPropagation(); mcStart(ev, el.dataset.mcH); }));
    $("[data-mc-box]").addEventListener("pointerdown", (ev) => { if (ev.target === ev.currentTarget) mcStart(ev, "move"); });
    window.addEventListener("pointermove", mcMove);
    window.addEventListener("pointerup", mcEnd);
    window.addEventListener("pointercancel", mcEnd);
    $$("[data-mc-in]").forEach((i) => i.addEventListener("input", () => {
      const key = { left: "l", right: "r", top: "t", bottom: "b" }[i.dataset.mcIn];
      mc[key] = Math.max(0, parseInt(i.value, 10) || 0);
      mc.dirty = true;
      mcClamp(); mcDraw(true);
    }));
    $$("[data-mc-in]").forEach((i) => i.addEventListener("change", () => mcDraw(false)));
    $("[data-mc-reset]").addEventListener("click", () => { mc.l = mc.r = mc.t = mc.b = 0; mc.dirty = true; mcDraw(false); });
    $("[data-mc-shot]").addEventListener("click", mcShot);
    $("[data-mc-apply]").addEventListener("click", async () => {
      if (busy) return;
      setBusy(true);
      const st = $("[data-mc-status]");
      st.textContent = "Saving…";
      try {
        const prefs = last && last.prefs ? last.prefs : {};
        const res = await apiFetch("/api/output/manual-crop", { method: "POST",
          body: JSON.stringify({ left: mc.l, right: mc.r, top: mc.t, bottom: mc.b, background: prefs.background }) });
        mc.dirty = false;
        setBusy(false);
        render(await apiFetch("/api/zoom/clean-broadcast"));
        st.textContent = res.message || "";
        say(`${res.message || "Saved."} ${res.applies || ""}`.trim(), res.pending_restart ? "warn" : "ok");
        loadPreviews();
      } catch (err) {
        setBusy(false);
        st.textContent = "";
        say(err.message || "Failed", "err");
      }
    });
    mcDraw(false);
  }

  async function refresh() {
    if (busy) return;
    try { render(await apiFetch("/api/zoom/clean-broadcast")); } catch (err) { /* keep the last state */ }
  }

  function setBusy(on) {
    busy = on;
    root.setAttribute("aria-busy", String(on));
    $$("[data-out-mode], [data-out-bg], [data-out-preset], [data-out-measure], [data-out-restore], [data-mc-apply]").forEach((el) => { el.disabled = on; });
  }

  async function send(action, extra = {}) {
    if (busy) return;
    setBusy(true);
    $("[data-out-status]").textContent = action === "apply" ? "Measuring the meeting on real frames…" : action === "restore" ? "Restoring…" : "Re-planning…";
    try {
      const prefs = last && last.prefs ? last.prefs : {};
      const body = Object.assign({ action }, action === "restore" ? {} : { policy: prefs.policy, background: prefs.background }, extra);
      const res = await apiFetch("/api/zoom/clean-broadcast", { method: "POST", body: JSON.stringify(body) });
      setBusy(false);
      render(await apiFetch("/api/zoom/clean-broadcast"));
      $("[data-out-status]").textContent = res.message || "";
      say(`${res.message || "Saved."} ${res.applies || ""}`.trim(), res.pending_restart || res.applied === false ? "warn" : "ok");
      loadPreviews();
    } catch (err) {
      setBusy(false);
      $("[data-out-status]").textContent = "";
      if (err.status === 409) {
        render(last, { level: "danger", html: `${esc(err.message)} <button type="button" class="btn btn-danger btn-sm" data-out-confirm-fill>Cut and fill anyway</button>` });
        return;
      }
      say(err.message || "Failed", "err");
      try { render(await apiFetch("/api/zoom/clean-broadcast")); } catch (e) { render(last); }
    }
  }

  async function choose(policy) {
    // The buttons show what the SERVER saved (render), never a choice that has not been accepted yet.
    await send(last && last.active ? "settings" : "apply", { policy });
  }

  $$("[data-out-mode]").forEach((b) => b.addEventListener("click", () => choose(b.dataset.outMode)));
  $$("[data-out-bg]").forEach((b) => b.addEventListener("click", () => {
    send(last && last.active ? "settings" : "apply", { background: b.dataset.outBg });
  }));
  $$("[data-out-preset]").forEach((b) => b.addEventListener("click", async () => {
    try {
      const r = await apiFetch("/api/output/preset", { method: "POST", body: JSON.stringify({ preset: b.dataset.outPreset }) });
      say(r.message, r.pending_restart ? "warn" : "ok");
      await refresh();
      loadPreviews();
    } catch (err) { say(err.message, "err"); }
  }));
  $("[data-out-measure]").addEventListener("click", () => send("apply"));
  $("[data-out-restore]").addEventListener("click", () => send("restore"));
  $("[data-out-refresh]").addEventListener("click", () => { refresh(); loadPreviews(); });
  $("[data-out-restart]").addEventListener("click", async () => { if (await restartEncoder()) setTimeout(refresh, 2500); });
  refresh().then(loadPreviews);
  setInterval(() => { if (!document.hidden) refresh(); }, 5000);
})();
