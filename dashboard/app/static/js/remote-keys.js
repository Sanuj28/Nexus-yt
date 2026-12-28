// Full on-screen keyboard for the remote desktop (shared by /vnc and /remote).
//
//  * Ctrl / Alt / Shift / Win: tap once = held for the next key only,
//    tap again = locked (stays down, also for typing on your real keyboard),
//    tap a third time = released.
//  * Caps Lock / Num Lock / Scroll Lock, Esc, Tab, Enter, arrows, Insert,
//    Delete, Home/End, PgUp/PgDn, PrtSc, Menu, F1-F12 and common shortcuts.
//  * "Keys to remote": in full screen the browser keeps Esc for itself (it
//    exits full screen) and OS shortcuts never reach the page. Where the
//    browser supports the Keyboard Lock API (Chrome, Edge) this sends Esc and
//    the other keys to the remote desktop instead; hold Esc ~2 seconds to
//    leave full screen. The on-screen Esc button works everywhere.
//
// Keys are sent as real key events with rfb.sendKey (same path noVNC's own
// keyboard uses), so nothing here touches the stream or the server.

const K = {
  Shift: [0xffe1, "ShiftLeft"], Ctrl: [0xffe3, "ControlLeft"], Alt: [0xffe9, "AltLeft"], Win: [0xffeb, "MetaLeft"],
  Caps: [0xffe5, "CapsLock"], Num: [0xff7f, "NumLock"], Scroll: [0xff14, "ScrollLock"],
  Esc: [0xff1b, "Escape"], Tab: [0xff09, "Tab"], Enter: [0xff0d, "Enter"], Bksp: [0xff08, "Backspace"],
  Del: [0xffff, "Delete"], Ins: [0xff63, "Insert"], Space: [0x20, "Space"], Print: [0xff61, "PrintScreen"], Menu: [0xff67, "ContextMenu"],
  Up: [0xff52, "ArrowUp"], Down: [0xff54, "ArrowDown"], Left: [0xff51, "ArrowLeft"], Right: [0xff53, "ArrowRight"],
  Home: [0xff50, "Home"], End: [0xff57, "End"], PgUp: [0xff55, "PageUp"], PgDn: [0xff56, "PageDown"],
};
for (let i = 1; i <= 12; i++) K["F" + i] = [0xffbe + i - 1, "F" + i];
for (const ch of "acdlrstvwxyz") K[ch] = [ch.charCodeAt(0), "Key" + ch.toUpperCase()];

const MODS = ["Ctrl", "Alt", "Shift", "Win"];
const LOCKS = [["Caps", "Caps Lock"], ["Num", "Num Lock"], ["Scroll", "Scroll Lock"]];
const KEYS_ROW = [["Esc", "Esc", "rk-esc"], ["Tab", "Tab"], ["Enter", "Enter"], ["Bksp", "⌫ Backspace"], ["Del", "Del"], ["Ins", "Ins"],
  ["Space", "Space", "rk-wide"], ["Print", "PrtSc"], ["Menu", "Menu"]];
const NAV_ROW = [["Left", "←"], ["Up", "↑"], ["Down", "↓"], ["Right", "→"], ["Home", "Home"], ["End", "End"], ["PgUp", "PgUp"], ["PgDn", "PgDn"]];
const COMBOS = [["Ctrl+Alt+Del", ["Ctrl", "Alt", "Del"]], ["Alt+Tab", ["Alt", "Tab"]], ["Alt+F4", ["Alt", "F4"]],
  ["Ctrl+C", ["Ctrl", "c"]], ["Ctrl+V", ["Ctrl", "v"]], ["Ctrl+X", ["Ctrl", "x"]], ["Ctrl+A", ["Ctrl", "a"]], ["Ctrl+Z", ["Ctrl", "z"]],
  ["Ctrl+T", ["Ctrl", "t"]], ["Ctrl+W", ["Ctrl", "w"]], ["Ctrl+L", ["Ctrl", "l"]], ["Ctrl+R", ["Ctrl", "r"]], ["Win+D", ["Win", "d"]]];

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const HOLD_MS = 60; // a key held for a moment is read more reliably than down+up in the same instant

/** Press and release one key on the remote desktop (used by the Esc buttons). */
export async function tapKey(rfb, name) {
  if (!rfb) return;
  rfb.sendKey(K[name][0], K[name][1], true);
  await sleep(HOLD_MS);
  rfb.sendKey(K[name][0], K[name][1], false);
}
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
const pref = (name, value) => {
  try { if (value === undefined) return localStorage.getItem(name); localStorage.setItem(name, value); } catch (e) { /* storage unavailable */ }
  return null;
};

/**
 * mountKeyPanel({ dock, host, getRfb, isReady, onToggle, floatAlways })
 *  dock        element the panel sits in normally (below the screen); optional.
 *  host        element that goes full screen; the panel floats inside it there.
 *              With floatAlways (or no dock) the panel always floats in host.
 *  getRfb()    the current noVNC RFB object, isReady() true while connected.
 * Returns { open(on), toggle(), isOpen(), reset(), el }.
 */
export function mountKeyPanel({ dock = null, host, getRfb, isReady, onToggle, floatAlways = false }) {
  const panel = document.createElement("div");
  panel.className = "rk-panel";
  panel.hidden = true;
  panel.setAttribute("role", "group");
  panel.setAttribute("aria-label", "On-screen keyboard for the remote desktop");
  const btn = (key, label, extra = "") => `<button type="button" class="rk-key ${extra}" data-key="${esc(key)}">${esc(label)}</button>`;
  panel.innerHTML = `
    <div class="rk-head">
      <strong>Keyboard</strong>
      <span class="rk-hint">Tap a modifier once for the next key, twice to hold it, three times to release. Letters in the wrong case? Tap Caps Lock once (it flips the remote's Caps Lock; this panel can't see its state).</span>
      <button type="button" class="rk-close" aria-label="Close keyboard">&times;</button>
    </div>
    <div class="rk-row" data-row="mods">
      ${MODS.map((m) => `<button type="button" class="rk-key rk-mod" data-mod="${m}" aria-pressed="false">${m}</button>`).join("")}
      ${LOCKS.map(([k, label]) => `<button type="button" class="rk-key rk-lock" data-lock="${k}" aria-pressed="false">${label}</button>`).join("")}
    </div>
    <div class="rk-row">${KEYS_ROW.map(([k, l, x]) => btn(k, l, x || "")).join("")}</div>
    <div class="rk-row">${NAV_ROW.map(([k, l]) => btn(k, l)).join("")}</div>
    <div class="rk-row">${Array.from({ length: 12 }, (_, i) => btn("F" + (i + 1), "F" + (i + 1), "rk-f")).join("")}</div>
    <div class="rk-row rk-combos">${COMBOS.map(([l, keys]) => `<button type="button" class="rk-key" data-combo="${esc(keys.join(","))}">${esc(l)}</button>`).join("")}</div>
    <label class="rk-capture" hidden><input type="checkbox" checked> <span>Send Esc and shortcut keys to the remote while in full screen <em>(hold Esc 2 s to leave full screen)</em></span></label>`;

  const modState = Object.fromEntries(MODS.map((m) => [m, 0])); // 0 off, 1 next key, 2 locked
  const lockState = Object.fromEntries(LOCKS.map(([k]) => [k, false]));
  let isOpen = false;
  const capture = panel.querySelector(".rk-capture");
  const captureBox = capture.querySelector("input");
  captureBox.checked = pref("zsdash-keys-capture") !== "0";

  const ready = () => Boolean(getRfb() && isReady());
  const raw = (name, down) => { const rfb = getRfb(); if (rfb && isReady()) rfb.sendKey(K[name][0], K[name][1], down); };
  const tap = async (name) => { raw(name, true); await sleep(HOLD_MS); raw(name, false); };

  function paint() {
    panel.querySelectorAll("[data-mod]").forEach((b) => {
      const s = modState[b.dataset.mod];
      b.classList.toggle("is-once", s === 1);
      b.classList.toggle("is-locked", s === 2);
      b.setAttribute("aria-pressed", String(s > 0));
      b.title = s === 1 ? "Held for the next key. Tap again to lock." : s === 2 ? "Locked down. Tap to release." : "";
    });
    panel.querySelectorAll("[data-lock]").forEach((b) => {
      b.classList.toggle("is-locked", lockState[b.dataset.lock]);
      b.setAttribute("aria-pressed", String(lockState[b.dataset.lock]));
    });
  }

  function setMod(name, state) {
    const was = modState[name];
    if (was === state) return;
    if (was === 0) raw(name, true);
    if (state === 0) raw(name, false);
    modState[name] = state;
  }
  // after a normal key: let go of the "next key only" modifiers
  function releaseOnce() {
    let any = false;
    for (const m of MODS) if (modState[m] === 1) { setMod(m, 0); any = true; }
    if (any) paint();
  }
  function reset() {
    for (const m of MODS) modState[m] = 0; // the connection is gone, nothing to release
    paint();
  }

  async function press(names) {
    if (!ready()) return;
    // modifiers named in the combo go down first, in order, and come up in reverse
    const down = [];
    for (const n of names) {
      if (MODS.includes(n) && modState[n] === 0) { raw(n, true); down.push(n); }
      else if (!MODS.includes(n)) await tap(n);
    }
    down.reverse().forEach((n) => raw(n, false));
    releaseOnce();
  }

  panel.addEventListener("click", async (e) => {
    const target = e.target.closest("button");
    if (!target) return;
    if (target.classList.contains("rk-close")) { api.open(false); return; }
    if (!ready()) { if (typeof toast === "function") toast("Remote desktop is not connected", "err"); return; }
    if (target.dataset.mod) {
      const m = target.dataset.mod;
      setMod(m, (modState[m] + 1) % 3);
      paint();
    } else if (target.dataset.lock) {
      // The remote's lock state cannot be read back, so these keys do not show an
      // on/off colour (it would be wrong as soon as the remote started out on).
      await tap(target.dataset.lock);
      if (typeof toast === "function") toast(`${target.textContent.trim()} sent: it flips the remote's setting`);
    } else if (target.dataset.key) {
      await press([target.dataset.key]);
    } else if (target.dataset.combo) {
      await press(target.dataset.combo.split(","));
    }
    try { navigator.vibrate && navigator.vibrate(8); } catch (err) { /* optional */ }
    // keep the remote screen focused so the real keyboard keeps working
    const rfb = getRfb();
    if (rfb) { try { rfb.focus({ preventScroll: true }); } catch (err) { /* older noVNC */ } }
  });
  // Buttons must not steal focus from the remote screen.
  panel.addEventListener("mousedown", (e) => { if (e.target.closest("button")) e.preventDefault(); });

  // Real keyboard: "next key only" modifiers are released after the key you type.
  host.addEventListener("keyup", (e) => {
    if (["Control", "Alt", "Shift", "Meta", "CapsLock", "NumLock", "ScrollLock"].includes(e.key)) return;
    setTimeout(releaseOnce, 0);
  }, true);

  // ------------------------------------------------ placement and full screen
  const fsEl = () => document.fullscreenElement || document.webkitFullscreenElement || null;
  function place() {
    const fs = fsEl();
    const inFs = Boolean(fs && (fs === host || fs.contains(host) || host.contains(fs)));
    const floatNow = floatAlways || !dock || inFs;
    panel.classList.toggle("rk-float", floatNow);
    const parent = floatNow ? (fs && host.contains(fs) ? fs : host) : dock;
    if (panel.parentElement !== parent) parent.appendChild(panel);
    capture.hidden = !(inFs && navigator.keyboard && navigator.keyboard.lock);
    panel.hidden = !isOpen;
  }

  async function lockKeys() {
    if (!(navigator.keyboard && navigator.keyboard.lock)) return;
    try {
      if (fsEl() && captureBox.checked) await navigator.keyboard.lock();
      else navigator.keyboard.unlock();
    } catch (err) { /* refused: the on-screen Esc button still works */ }
  }
  captureBox.addEventListener("change", () => { pref("zsdash-keys-capture", captureBox.checked ? "1" : "0"); lockKeys(); });
  function onFullscreen() {
    place();
    lockKeys();
    const rfb = getRfb();
    if (fsEl() && rfb) { try { rfb.focus({ preventScroll: true }); } catch (err) { /* older noVNC */ } }
    if (fsEl() && navigator.keyboard && navigator.keyboard.lock && captureBox.checked && typeof toast === "function") {
      toast("Full screen: Esc now goes to the remote desktop. Hold Esc for 2 seconds to leave.");
    }
  }
  document.addEventListener("fullscreenchange", onFullscreen);
  document.addEventListener("webkitfullscreenchange", onFullscreen);

  const api = {
    el: panel,
    isOpen: () => isOpen,
    open(on) {
      isOpen = Boolean(on);
      place();
      if (onToggle) onToggle(isOpen);
    },
    toggle() { api.open(!isOpen); },
    reset,
  };
  place();
  return api;
}
