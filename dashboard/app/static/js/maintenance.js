// Settings page: side tabs, Site Backup and Site Update. Kept apart from
// config.js on purpose, so a fault elsewhere on the Settings page cannot
// disable backup or rollback.
(function () {
  const $ = (id) => document.getElementById(id);
  const layout = $("settings-layout");
  if (!layout) return;
  const API = "/api/maintenance";

  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  const size = (n) => {
    if (n >= 1073741824) return `${(n / 1073741824).toFixed(1)} GB`;
    if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`;
    return `${Math.ceil(n / 1024)} KB`;
  };
  const day = (t) => new Date(t * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
  const when = (t) => `${day(t)}, ${new Date(t * 1000).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`;
  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const send = (path, body, method = "POST") => apiFetch(API + path, { method, body: JSON.stringify(body) });
  const EVERY = { 6: "every 6 hours", 12: "every 12 hours", 24: "every day" };

  let data = null;       // last /status reply
  let packageId = null;  // checked update package

  // ---------------------------------------------------------------- tabs

  const tabs = [...layout.querySelectorAll("[data-tab]")];
  const panels = [...layout.querySelectorAll("[data-panel]")];

  function showTab() {
    const wanted = window.location.hash.slice(1);
    // other anchors (such as #zoom-account) belong to the first tab
    const name = tabs.some((t) => t.dataset.tab === wanted) ? wanted : "general";
    tabs.forEach((t) => {
      const on = t.dataset.tab === name;
      t.classList.toggle("is-active", on);
      if (on) t.setAttribute("aria-current", "true"); else t.removeAttribute("aria-current");
    });
    panels.forEach((p) => { p.hidden = p.dataset.panel !== name; });
    return name;
  }

  window.addEventListener("hashchange", () => {
    if (showTab() !== "general") { window.scrollTo(0, 0); refresh(); }
  });

  // ---------------------------------------------------------------- helpers

  // Resolves with the typed password, or null if the dialog is dismissed.
  function askPassword(title, message, { confirmText = "Continue", danger = false } = {}) {
    return new Promise((resolve) => {
      const backdrop = document.createElement("div");
      backdrop.className = "modal-backdrop";
      backdrop.innerHTML = `
        <form class="modal" role="dialog" aria-modal="true" aria-labelledby="mnt-ask-title">
          <h3 id="mnt-ask-title">${esc(title)}</h3>
          <p>${esc(message)}</p>
          <div class="field">
            <label class="label" for="mnt-password">Admin password</label>
            <input class="input" type="password" id="mnt-password" autocomplete="current-password" required>
          </div>
          <div class="btn-row">
            <button type="button" class="btn btn-secondary" data-cancel>Cancel</button>
            <button type="submit" class="btn ${danger ? "btn-danger" : "btn-primary"}">${esc(confirmText)}</button>
          </div>
        </form>`;
      document.body.appendChild(backdrop);
      let release = null;
      const done = (value) => { release(); backdrop.remove(); resolve(value); };
      release = trapFocus(backdrop, () => done(null));
      backdrop.querySelector("input").focus();
      backdrop.querySelector("[data-cancel]").addEventListener("click", () => done(null));
      backdrop.addEventListener("click", (e) => { if (e.target === backdrop) done(null); });
      backdrop.querySelector("form").addEventListener("submit", (e) => {
        e.preventDefault();
        const value = backdrop.querySelector("input").value;
        if (value) done(value);
      });
    });
  }

  async function run(btn, fn) {
    await withLoading(btn, async () => {
      try { await fn(); } catch (err) { toast(esc(err.message), "err"); }
    });
    paintButtons();
  }

  // ---------------------------------------------------------------- status

  async function refresh({ fillForm = false } = {}) {
    try {
      data = await apiFetch(`${API}/status`);
    } catch (err) {
      $("mnt-hero-title").textContent = "Could not load backup status";
      $("mnt-hero-sub").textContent = err.message;
      return;
    }
    paintBackup(fillForm);
    paintUpdate();
    paintButtons();
  }

  function githubReady() { return Boolean(data && data.github.repo && data.github.token_hint); }

  function paintButtons() {
    $("btn-mnt-github-now").disabled = !githubReady();
    $("btn-mnt-github-now-top").disabled = !githubReady();
    $("btn-mnt-rollback").disabled = !(data && data.can_rollback);
    $("btn-mnt-install").disabled = !packageId;
  }

  function paintBackup(fillForm) {
    const gh = data.github;
    const newest = Math.max(0, ...data.backups.map((b) => b.created), gh.last_ok ? gh.last_ok.at : 0);
    const failing = Boolean(gh.last_error);
    const hero = $("mnt-hero");
    hero.classList.toggle("is-problem", failing);
    $("mnt-hero-mark").querySelector("use").setAttribute("href", failing ? "#i-alert-triangle" : newest ? "#i-check" : "#i-info");
    $("mnt-hero-title").textContent = newest ? `Last backup: ${when(newest)}` : "No backup yet";
    if (failing) $("mnt-hero-sub").textContent = `The last GitHub backup failed: ${gh.last_error.message}`;
    else if (gh.interval_hours) $("mnt-hero-sub").textContent = `Auto backup to GitHub is on: ${EVERY[gh.interval_hours]}.`;
    else $("mnt-hero-sub").textContent = "Auto backup to GitHub is off.";

    const { database, images, recordings } = data.stats;
    $("mnt-size-db").textContent = size(database);
    $("mnt-size-img").textContent = size(images.size);
    $("mnt-count-img").textContent = images.count ? "Watermark" : "None uploaded";
    $("mnt-size-rec").textContent = size(recordings.size);
    $("mnt-count-rec").textContent = `${plural(recordings.count, "file")}, not in backups`;
    $("mnt-size-last").textContent = data.backups.length ? size(data.backups[0].size) : "–";

    $("mnt-saved-count").textContent = data.backups.length;
    $("mnt-empty").hidden = data.backups.length > 0;
    $("mnt-rows").innerHTML = data.backups.map((b) => `
      <li>
        <div><span class="mono">${esc(b.name)}</span><span>${esc(when(b.created))} &middot; ${size(b.size)}</span></div>
        <button type="button" class="btn btn-secondary btn-sm" data-download="${esc(b.name)}">Download</button>
        <button type="button" class="btn btn-danger-ghost btn-sm" data-delete="${esc(b.name)}">Delete</button>
      </li>`).join("");

    const pill = $("mnt-github-pill");
    pill.classList.toggle("is-failing", failing);
    pill.classList.toggle("is-on", !failing && gh.interval_hours > 0);
    pill.textContent = failing ? "Failing" : gh.interval_hours ? `Auto (${gh.interval_hours}h)` : "Off";

    const result = $("mnt-github-result");
    result.hidden = !gh.last_ok && !gh.last_error;
    result.classList.toggle("is-error", failing);
    if (failing) result.textContent = `Failed ${when(gh.last_error.at)}: ${gh.last_error.message}`;
    else if (gh.last_ok) {
      result.textContent = `Success: ${gh.last_ok.name} (${size(gh.last_ok.size)}, ${plural(gh.last_ok.files, "file")}) · ${when(gh.last_ok.at)}`;
    }

    $("mnt-token").placeholder = gh.token_hint ? `Saved (ends in ${gh.token_hint}). Paste to replace` : "Paste a token";
    $("btn-mnt-forget").hidden = !gh.token_hint;
    if (fillForm) {
      $("mnt-repo").value = gh.repo;
      $("mnt-token").value = "";
      $("mnt-github-images").checked = gh.include_images;
      const choice = document.querySelector(`input[name="mnt-every"][value="${gh.interval_hours}"]`);
      if (choice) choice.checked = true;
    }
  }

  function paintUpdate() {
    const last = data.last_change;
    $("mnt-version").textContent = data.note || data.version;
    $("mnt-version").title = `Build ${data.version}`;
    $("mnt-python").textContent = `v${data.python}`;
    $("mnt-last").textContent = last ? day(last.at) : "Never";
    $("mnt-last").title = last ? when(last.at) : "";
    $("mnt-last-label").textContent = last && last.last_action === "rollback" ? "Last Restore" : "Last Update";
    $("mnt-filecount").textContent = data.file_count === null ? "–" : plural(data.file_count, "file");
    $("mnt-note-line").hidden = !data.note;
    $("mnt-note-text").textContent = data.note;
    $("mnt-files").hidden = data.files.length === 0;
    $("mnt-files-title").textContent = `${plural(data.file_count || 0, "file")} installed by the last change`;
    $("mnt-files-list").textContent = data.files.join("\n");
  }

  // ---------------------------------------------------------------- backups

  async function download(name, secret) {
    const res = await fetch(`${API}/backups/${encodeURIComponent(name)}/download`, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": csrfToken() },
      body: JSON.stringify({ password: secret }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.error || body.detail || `Download failed (${res.status})`);
    }
    const url = URL.createObjectURL(await res.blob());
    const link = Object.assign(document.createElement("a"), { href: url, download: name });
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  }

  layout.querySelectorAll("[data-backup-download]").forEach((btn) => btn.addEventListener("click", async () => {
    const secret = await askPassword("Download a backup", "A new backup is made, saved on the server and downloaded. Keep the file private.", { confirmText: "Download" });
    if (!secret) return;
    run(btn, async () => {
      const made = await send("/backups", { password: secret, include_images: $("mnt-include-images").checked });
      await download(made.name, secret);
      if (made.skipped.length) toast(esc(`Backup made without ${made.skipped.join(", ")}: no permission to read it.`), "err");
      else toast(`Backup downloaded: ${esc(made.name)}`);
      await refresh();
    });
  }));

  $("mnt-rows").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-download], button[data-delete]");
    if (!btn) return;
    const name = btn.dataset.download || btn.dataset.delete;
    if (btn.dataset.download) {
      const secret = await askPassword("Download backup", name, { confirmText: "Download" });
      if (secret) run(btn, () => download(name, secret));
      return;
    }
    const secret = await askPassword("Delete backup", `${name} will be removed from the server. This cannot be undone.`, { confirmText: "Delete", danger: true });
    if (secret) run(btn, async () => {
      await send(`/backups/${encodeURIComponent(name)}`, { password: secret }, "DELETE");
      await refresh();
    });
  });

  // ---------------------------------------------------------------- GitHub

  function formValues() {
    return {
      repo: $("mnt-repo").value.trim(),
      token: $("mnt-token").value.trim(),
      interval_hours: Number(document.querySelector('input[name="mnt-every"]:checked').value),
      include_images: $("mnt-github-images").checked,
    };
  }

  function formChanged() {
    const now = formValues();
    const gh = data.github;
    return now.repo !== gh.repo || Boolean(now.token)
      || now.interval_hours !== gh.interval_hours || now.include_images !== gh.include_images;
  }

  $("mnt-github").addEventListener("submit", async (e) => {
    e.preventDefault();
    const values = formValues();
    const secret = await askPassword("Save backup settings", values.repo
      ? `Backups with your database will be sent to ${values.repo}.` : "The repository will be cleared.", { confirmText: "Save" });
    if (!secret) return;
    run($("btn-mnt-github-save"), async () => {
      await send("/github/settings", { ...values, password: secret });
      toast(values.interval_hours ? "Saved. A backup that is due starts within a minute." : "Settings saved.");
      await refresh({ fillForm: true });
    });
  });

  $("btn-mnt-forget").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const secret = await askPassword("Remove saved token", "Automatic backup to GitHub will be turned off.", { confirmText: "Remove", danger: true });
    if (!secret) return;
    run(btn, async () => {
      await send("/github/settings", {
        repo: data.github.repo, token: "", interval_hours: 0, include_images: data.github.include_images,
        remove_token: true, password: secret,
      });
      await refresh({ fillForm: true });
    });
  });

  [$("btn-mnt-github-now"), $("btn-mnt-github-now-top")].forEach((btn) => btn.addEventListener("click", async () => {
    if (formChanged()) { toast("Save your GitHub settings first", "err"); return; }
    const secret = await askPassword("Backup to GitHub", `Upload a new backup to ${data.github.repo} now.`, { confirmText: "Back up" });
    if (!secret) return;
    run(btn, async () => {
      try {
        const made = await send("/github/backup", { password: secret });
        toast(`Uploaded to GitHub: ${esc(made.name)}`);
      } finally {
        await refresh();
      }
    });
  }));

  // ---------------------------------------------------------------- update

  function summary(title, files, failed) {
    $("mnt-summary").hidden = false;
    $("mnt-summary").classList.toggle("is-error", Boolean(failed));
    $("mnt-summary-title").textContent = title;
    $("mnt-summary-files").textContent = files.join("\n");
    $("mnt-summary-files").hidden = files.length === 0;
  }

  // Picking a file checks it right away. Nothing in the package is run.
  async function checkPackage() {
    const input = $("mnt-file");
    const file = input.files[0];
    packageId = null;
    paintButtons();
    $("mnt-summary").hidden = true;
    if (!file) return;
    input.disabled = true;
    summary("Checking the package…", []);
    try {
      const form = new FormData();
      form.append("package", file);
      const result = await apiFetch(`${API}/update/check`, { method: "POST", body: form });
      const names = [...result.changed.map((f) => `changed  ${f}`), ...result.added.map((f) => `added    ${f}`),
        ...result.removed.map((f) => `removed  ${f}`)];
      if (names.length) {
        packageId = result.package_id;
        summary(`Ready to install: ${result.changed.length} changed, ${result.added.length} added, ${result.removed.length} removed`, names);
      } else summary("This package is the same as the installed version.", []);
    } catch (err) {
      summary(err.message, [], true);
      input.value = "";  // so the same file can be picked again
    } finally {
      input.disabled = false;
      paintButtons();
    }
  }

  $("mnt-file").addEventListener("change", checkPackage);

  const drop = $("mnt-drop");
  ["dragenter", "dragover"].forEach((type) => drop.addEventListener(type, (e) => { e.preventDefault(); drop.classList.add("is-over"); }));
  ["dragleave", "drop"].forEach((type) => drop.addEventListener(type, () => drop.classList.remove("is-over")));
  drop.addEventListener("drop", (e) => {
    e.preventDefault();
    if ($("mnt-file").disabled || !e.dataTransfer.files.length) return;
    $("mnt-file").files = e.dataTransfer.files;
    checkPackage();
  });

  function waitForRestart(restarting) {
    if (!restarting) { toast("Files replaced. Restart the dashboard service to use them."); return refresh(); }
    $("mnt-restart").hidden = false;
    let tries = 0;
    const poll = async () => {
      tries += 1;
      try {
        const res = await fetch("/health", { cache: "no-store" });
        if (res.ok) { window.location.reload(); return; }
      } catch (e) { /* still restarting */ }
      if (tries < 45) setTimeout(poll, 2000);
      else $("mnt-restart-text").textContent =
        "The dashboard has not come back. Check it on the server: sudo systemctl status dashboard";
    };
    // wait until the old process has had time to exit
    setTimeout(poll, 8000);
    return undefined;
  }

  $("btn-mnt-install").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const id = packageId;
    if (!id) return;
    const secret = await askPassword("Install update", "Only install packages you trust. The dashboard will restart; the live stream keeps running.", { confirmText: "Install" });
    if (!secret) return;
    run(btn, async () => {
      const result = await send("/update/install", { password: secret, package_id: id, note: $("mnt-note").value });
      packageId = null;
      $("mnt-file").value = "";
      $("mnt-summary").hidden = true;
      await waitForRestart(result.restarting);
    });
  });

  $("btn-mnt-rollback").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    const secret = await askPassword("Restore previous version", "The dashboard goes back to the version before the last change, then restarts.", { confirmText: "Restore", danger: true });
    if (!secret) return;
    run(btn, async () => waitForRestart((await send("/update/rollback", { password: secret })).restarting));
  });

  showTab();
  refresh({ fillForm: true });
})();
