// Code for the confirm page (confirm.html). It runs after config.js and app.js.
// A file, not a <script> in the page: the page's Content-Security-Policy
// allows only scripts from this site (script-src 'self').
(function () {
  // Show one block and move focus to its heading, so a screen reader reads the result.
  const show = (id) => {
    ["ask", "ok", "bad", "cut", "fail"].forEach((x) => (document.getElementById(x).hidden = x !== id));
    const h = document.querySelector("#" + id + " h1");
    h.tabIndex = -1;
    h.focus();
  };
  const go = document.getElementById("go");
  const t = JSA.token();
  if (!t) return show("cut");

  // Nothing happens until the person presses the button.
  let busy = false, lost = false;
  const OFTEN = { daily: "every weekday", twice_weekly: "on Mondays and Thursdays", weekly: "on Mondays" };
  // Plain words for a failed connection, as on the sign-up form (sign-up.js).
  const FAIL = {
    offline: ["No internet connection", "Your link can still work. Connect to the internet. Then press Try again."],
    network: ["I cannot connect to my server", "Your link can still work. Make sure that you have an internet connection. Then press Try again."],
    // The server can confirm after the page stops waiting.
    timeout: ["My server did not answer in time", "It is possible that your confirmation worked. Press Try again to check."],
  };

  // Show the settings that the link applies before the person presses
  // Confirm: a stranger can send the form with someone else's address.
  // Read only, so a link scanner that opens the page changes nothing.
  if (JSA.configured) JSA.rpc("confirm_preview", { p_token: t }).then((r) => {
    if (busy || document.getElementById("ask").hidden) return;   // the person pressed Confirm first
    if (!r.ok) return show("bad");
    const place = r.location ? r.location + (r.remote ? " or remote" : "") : (r.remote ? "Remote" : "");
    const dl = document.getElementById("what");
    [["Jobs", r.wants], ["Place", place], ["How often", OFTEN[r.frequency]], ["First name", r.first_name]].forEach(([k, v]) => {
      if (!v) return;
      const dt = document.createElement("dt"), dd = document.createElement("dd");
      dt.textContent = k;
      dd.textContent = v;   // text, never HTML: a stranger can type anything in the form
      dl.append(dt, dd);
    });
    document.getElementById("what-p").hidden = false;
  }).catch(() => {
    // No list, but the button still works. Say why there is no list.
    if (!busy) document.getElementById("what-none").hidden = false;
  });
  async function confirm(e) {
    if (busy) return;
    busy = true;
    // aria-disabled, not disabled: a disabled button loses focus.
    const btn = e.currentTarget, label = btn.textContent;
    btn.setAttribute("aria-disabled", "true");
    btn.textContent = "Confirming…";
    try {
      await send();
    } finally {
      busy = false;
      btn.removeAttribute("aria-disabled");
      btn.textContent = label;
    }
  }
  go.addEventListener("click", confirm);
  document.getElementById("retry").addEventListener("click", confirm);

  async function send() {
    if (!JSA.configured) {
      document.getElementById("ok-title").textContent = "Preview mode";
      document.getElementById("ok-text").textContent = "The database is not connected yet, so nothing was confirmed.";
      return show("ok");
    }
    try {
      const res = await JSA.rpc("confirm_subscription", { p_token: t });
      if (!res.ok) {
        // An earlier try may have reached the server and used the link.
        if (lost) document.querySelector("#bad p").textContent =
          "It is possible that your earlier try worked: the link works only once. If you get job emails, you are signed up. If not, send the form again to get a new link.";
        return show("bad");
      }
      const often = OFTEN[res.frequency];
      if (res.first_name) document.getElementById("ok-title").textContent = "Confirmed. Thank you, " + res.first_name;
      if (often) document.getElementById("ok-text").textContent =
        "I check for new job ads " + often + ", early in the morning (UK time). If you are new, I also check at my next run. I email you only when I find new job ads.";
      // A way out before the first job email arrives
      if (res.manage) {
        document.getElementById("leave").href = "unsubscribe.html?token=" + encodeURIComponent(res.manage);
        document.getElementById("leave-p").hidden = false;
      }
      show("ok");
    } catch (e) {
      // A failed request is not a dead link: the link can still work.
      const h = document.querySelector("#fail h1"), p = document.querySelector("#fail p");
      if (!/^(offline|http_)/.test(e.message)) lost = true;   // no answer: it may have worked
      if (FAIL[e.message]) {
        [h.textContent, p.textContent] = FAIL[e.message];
      } else if (!document.getElementById("fail").hidden) {
        h.textContent = "Something went wrong again";
        p.textContent = "Your link can still work. Try again in a few minutes.";
      }
      show("fail");
    }
  }
})();
