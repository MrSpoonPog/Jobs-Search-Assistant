// Code for the unsubscribe page (unsubscribe.html). It runs after config.js and app.js.
// A file, not a <script> in the page: the page's Content-Security-Policy
// allows only scripts from this site (script-src 'self').
(function () {
  // Show one block and move focus to its heading, so a screen reader reads the result.
  const show = (id) => {
    ["ask", "ok", "bad", "cut"].forEach((x) => (document.getElementById(x).hidden = x !== id));
    if (id === "ask") return;
    const h = document.querySelector("#" + id + " h1");
    h.tabIndex = -1;
    h.focus();
  };
  const t = JSA.token();
  if (!t) return show("cut");
  const btn = document.getElementById("go");
  let busy = false, lost = false;
  // Plain words for a failed connection, as on the sign-up form (sign-up.js).
  const MESSAGES = {
    offline: "There is no internet connection, so I have not deleted anything. Connect to the internet. Then press Try again.",
    network: "I cannot connect to my server. Make sure that you have an internet connection. Then press Try again.",
    // The server can delete after the page stops waiting.
    timeout: "My server did not answer in time. It is possible that I deleted your details. Press Try again to check.",
  };
  // A button, not an automatic delete: email link scanners open links
  // without a person, and they must not unsubscribe anyone.
  btn.addEventListener("click", async () => {
    if (!JSA.configured) {
      document.getElementById("ok-title").textContent = "Preview mode";
      document.getElementById("ok-text").textContent = "The database is not connected yet, so nothing was deleted.";
      return show("ok");
    }
    if (busy) return;
    busy = true;
    btn.setAttribute("aria-disabled", "true");   // not disabled: keep focus on the button
    btn.textContent = "Deleting…";
    try {
      const res = await JSA.rpc("unsubscribe", { p_token: t });
      if (!res.ok && lost) document.querySelector("#bad p").textContent =
        "It is possible that your earlier try worked. If you get no more job emails, I deleted your details.";
      show(res.ok ? "ok" : "bad");
    } catch (e) {
      busy = false;
      btn.removeAttribute("aria-disabled");
      btn.textContent = "Try again";
      const err = document.getElementById("error");
      const again = err.classList.contains("show");
      if (!/^(offline|http_)/.test(e.message)) lost = true;   // no answer: it may have worked
      err.textContent = MESSAGES[e.message]
        || (again ? "Something went wrong again. Try again in a few minutes."
          : "Something went wrong on my side. Try again in a minute.");
      err.classList.add("show");
      btn.focus();
    }
  });
})();
