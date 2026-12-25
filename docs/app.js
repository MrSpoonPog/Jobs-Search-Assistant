// Shared code for the sign-up pages.
(function () {
  const cfg = window.JSA_CONFIG || {};

  // Put the brand name everywhere it is asked for.
  document.querySelectorAll("[data-brand]").forEach((el) => {
    el.textContent = cfg.brand || "Low Noise";
  });
  if (cfg.brand) document.title = document.title.replace("Low Noise", cfg.brand);

  // Without JavaScript the page says to allow it; with it, the address or
  // the true reason why there is none.
  document.querySelectorAll("[data-contact]").forEach((el) => {
    el.textContent = "";
    if (cfg.contactEmail) {
      const a = document.createElement("a");
      a.href = "mailto:" + cfg.contactEmail;
      a.textContent = cfg.contactEmail;
      el.appendChild(a);
    } else {
      el.textContent = "no email address is set yet";
    }
  });

  // A promise to answer by email only when there is an address to email.
  if (!cfg.contactEmail) document.querySelectorAll("[data-needs-contact]").forEach((el) => { el.hidden = true; });

  // Sign the maker's note, or hide the signature line if no name is set.
  document.querySelectorAll("[data-maker]").forEach((el) => {
    if (cfg.makerName) el.textContent = cfg.makerName;
    else if (el.closest(".sign")) el.closest(".sign").hidden = true;
  });

  // Support buttons: hide each one that has no link, hide the card if both empty.
  document.querySelectorAll("[data-support]").forEach((card) => {
    let shown = 0;
    card.querySelectorAll("[data-link]").forEach((a) => {
      const url = cfg[a.dataset.link];
      // Only an https link: never a "javascript:" link, even by mistake.
      if (/^https:\/\/[^\s"'<>]+$/i.test(url || "")) { a.href = url; shown++; } else { a.hidden = true; }
    });
    if (!shown && !card.hasAttribute("data-keep")) card.hidden = true;
  });

  function headers() {
    const key = cfg.supabaseAnonKey || "";
    const h = { "Content-Type": "application/json", apikey: key };
    // Old-style anon keys are JWTs (start with "eyJ") and also go in
    // Authorization. New "sb_publishable_" keys go in apikey only.
    if (key.startsWith("eyJ")) h.Authorization = "Bearer " + key;
    return h;
  }

  // Call one of the 3 public database functions. Stop after 20 seconds, so
  // that a page never shows "Sending…" for ever.
  async function rpc(name, body) {
    if (!cfg.supabaseUrl) throw new Error("not_configured");
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), 20000);
    try {
      const res = await fetch(cfg.supabaseUrl.replace(/\/$/, "") + "/rest/v1/rpc/" + name, {
        method: "POST", headers: headers(), body: JSON.stringify(body), signal: stop.signal,
      });
      if (!res.ok) throw new Error("http_" + res.status);
      return await res.json();
    } catch (e) {
      // With no connection, say so: it is not a problem on my side.
      if (navigator.onLine === false) throw new Error("offline");
      // No answer in 20 seconds: the server possibly did the work.
      if (e.name === "AbortError") throw new Error("timeout");
      // fetch gives a TypeError when it cannot connect (bad Wi-Fi, a
      // blocker, my server down). The phone can still say "online".
      if (e instanceof TypeError) throw new Error("network");
      throw e;
    } finally {
      clearTimeout(timer);
    }
  }

  function token() {
    const t = new URLSearchParams(location.search).get("token") || "";
    return /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(t) ? t : "";
  }

  window.JSA = { cfg, rpc, token, configured: Boolean(cfg.supabaseUrl && cfg.supabaseAnonKey) };
})();
