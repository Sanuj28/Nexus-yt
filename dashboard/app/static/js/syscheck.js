(function () {
  const list = document.getElementById("syscheck-list");
  if (!list) return;
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const LABEL = { ok: "OK", warn: "Check", fail: "Problem" };

  async function load(btn) {
    const run = async () => {
      try {
        const res = await apiFetch("/api/system/checks");
        list.innerHTML = res.checks.map((c) => `
          <li class="syscheck-row">
            <span class="badge ${c.status === "fail" ? "badge-error" : ""} syscheck-${esc(c.status)}">${LABEL[c.status] || esc(c.status)}</span>
            <span class="syscheck-label">${esc(c.label)}</span>
            <span class="hint m-0 syscheck-detail">${esc(c.detail)}</span>
          </li>`).join("");
        const bad = res.checks.filter((c) => c.status !== "ok").length;
        document.getElementById("syscheck-time").textContent =
          (bad ? `${bad} item${bad === 1 ? "" : "s"} need attention. ` : "Everything looks fine. ") +
          "Checked " + new Date(res.checked_at * 1000).toLocaleTimeString() + ".";
      } catch (err) { list.innerHTML = `<li class="hint">${esc(err.message)}</li>`; }
    };
    if (btn) await withLoading(btn, run); else await run();
  }

  document.getElementById("btn-syscheck").onclick = (e) => load(e.currentTarget);
  document.getElementById("btn-syscheck-reboot").onclick = async () => {
    const ok = await confirmDialog(
      "This immediately reboots the server, ending any live stream and dropping the meeting. This cannot be undone.",
      { danger: true, confirmText: "Reboot now", requireText: "REBOOT" });
    if (!ok) return;
    try {
      await apiFetch("/api/reboot", { method: "POST", body: JSON.stringify({ confirm: "REBOOT" }) });
      toast("Rebooting - the dashboard will be back in about a minute.");
    } catch (err) { toast(err.message, "err"); }
  };
  load();
})();
