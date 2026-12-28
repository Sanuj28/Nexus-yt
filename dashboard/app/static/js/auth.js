// Signup page: show/hide password and inline messages (the login page uses login.js).
(function () {
  document.querySelectorAll("[data-reveal]").forEach((btn) => btn.addEventListener("click", () => {
    const input = document.getElementById(btn.dataset.reveal);
    const show = input.type === "password";
    const label = show ? "Hide password" : "Show password";
    input.type = show ? "text" : "password";
    btn.setAttribute("aria-pressed", String(show));
    btn.setAttribute("aria-label", label);
    btn.dataset.tooltip = label;
    btn.querySelector("use").setAttribute("href", show ? "#i-eye-off" : "#i-eye");
  }));

  const form = document.getElementById("login-form");
  if (!form) return; // signup uses the browser's own checks
  const fields = Array.from(form.querySelectorAll("input[required]"));
  const submit = document.getElementById("login-submit");
  const check = (input) => {
    // spaces can be part of a password, but not a whole username
    const empty = (input.id === "password" ? input.value : input.value.trim()) === "";
    document.getElementById(`${input.id}-error`).hidden = !empty;
    input.setAttribute("aria-invalid", String(empty));
    return !empty;
  };
  fields.forEach((input) => input.addEventListener("input", () => {
    if (input.getAttribute("aria-invalid") === "true") check(input);
  }));
  form.addEventListener("submit", (e) => {
    const ok = fields.map(check);
    if (ok.includes(false)) {
      e.preventDefault();
      fields[ok.indexOf(false)].focus();
      return;
    }
    submit.classList.add("is-loading");
  });
  // coming back with the Back button must not leave the button spinning
  window.addEventListener("pageshow", () => submit.classList.remove("is-loading"));
})();
