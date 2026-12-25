// Code for the sign-up page (index.html). It runs after config.js and app.js.
// A file, not a <script> in the page: the page's Content-Security-Policy
// allows only scripts from this site (script-src 'self').
(function () {
  const form = document.getElementById("signup");
  const btn = document.getElementById("submit");
  const err = document.getElementById("error");
  const preview = document.getElementById("preview");

  // Size the sample email frame to its content, so it does not scroll inside.
  const frame = document.getElementById("sample-frame");
  // body, not documentElement: the height of documentElement never gets smaller.
  const size = () => {
    try { frame.style.height = frame.contentDocument.body.scrollHeight + "px"; } catch (e) {}
  };
  const loaded = () => {
    size();
    // Again when the content changes height (larger text or text spacing).
    try { new ResizeObserver(size).observe(frame.contentDocument.body); } catch (e) {}
  };
  frame.addEventListener("load", loaded);
  // This file runs after the whole page is read (defer). The frame can load
  // before that, and then its load event does not come again.
  try {
    const d = frame.contentDocument;
    if (d.readyState === "complete" && d.URL !== "about:blank") loaded();
  } catch (e) {}
  window.addEventListener("resize", size);

  const MESSAGES = {
    invalid_email: "Enter your email address in the correct format, like name@example.com.",
    invalid_prefs: "Tell me at least one job you want.",
    busy: "I have too many sign-ups at the moment. Try again in 1 hour. If you see this message again, try again tomorrow.",
    offline: "There is no internet connection. Connect to the internet. Then try again.",
    network: "I cannot connect to my server. Make sure that you have an internet connection. Then try again.",
    timeout: "My server did not answer in time. It is possible that I sent you an email. Look in your inbox. If there is no email from me, try again.",
  };

  const submitRow = form.querySelector(".submit-row");

  // A problem with one field shows straight under that field, so it is in
  // view on a phone and a screen reader reads it with the field.
  function showError(msg, field) {
    clearError();
    if (field) {
      // "Make it more precise" can be folded away, with the field inside it.
      const fold = field.closest("details");
      if (fold) fold.open = true;
      field.after(err);
      field.setAttribute("aria-invalid", "true");
      field.setAttribute("aria-describedby", "error");
    } else {
      submitRow.after(err);
    }
    err.textContent = msg;
    err.classList.add("show");
    if (field) field.focus();
    // A server error below the screen, or a field that the browser shows
    // at the bottom of the screen after "Make it more precise" opens.
    err.scrollIntoView({ block: "nearest" });
  }

  function clearError() {
    err.classList.remove("show");
    form.querySelectorAll("[aria-invalid]").forEach((x) => {
      x.removeAttribute("aria-invalid");
      x.removeAttribute("aria-describedby");
    });
  }

  form.addEventListener("input", (e) => {
    if (e.target.getAttribute("aria-invalid") === "true") clearError();
  });

  let sending = false, failed = false;
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (sending) return;   // a second tap while the first send waits
    clearError();
    const f = form.elements;

    const email = f.email.value.trim();
    if (!email) return showError("Enter your email address.", f.email);
    // The same rule as the database (supabase/schema.sql, subscribe).
    if (!/^[a-z0-9.!#$%&'*+\/=?^_`{|}~-]+@[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$/i.test(email)) {
      return showError(MESSAGES.invalid_email, f.email);
    }
    if (!f.wants.value.trim()) return showError(MESSAGES.invalid_prefs, f.wants);
    // The same split as subscribers.py: only the first 3 jobs are searched.
    // " or " in any case. No split at a "/" next to a number:
    // "24/7 support worker" is 1 job.
    const jobs = f.wants.value.split(/[,;\n]| or /i)
      .flatMap((part) => (/\d\s*\/|\/\s*\d/.test(part) ? [part] : part.split("/")))
      .filter((w) => w.trim().length > 1);
    // Emoji or marks alone match no job ad, so no email would come. As
    // subscribers.py: a job needs a letter (accents removed) or a number.
    const hasWord = (w) => /[a-z0-9]/.test(w.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase());
    if (!jobs.some(hasWord)) return showError(MESSAGES.invalid_prefs, f.wants);
    if (jobs.length > 3) {
      return showError("Enter 3 jobs or fewer. Then try again.", f.wants);
    }
    // The same rule as the database: every job email shows the first name.
    // After the job check: the errors come in the order of the fields.
    if (/[0-9@\/:.<>]/.test(f.first_name.value)) {
      return showError("Do not use numbers or the characters @ / : . < > in your first name.", f.first_name);
    }
    // The same split and limits as subscribers.py: 5 words, 30 characters each.
    const leaveOut = f.exclude.value.split(/[,;\n]/).map((w) => w.trim().replace(/\s+/g, " "))
      .filter((w) => w.length > 1);
    if (leaveOut.length > 5) {
      return showError("Enter 5 or fewer, with a comma between them. Then try again.", f.exclude);
    }
    if (leaveOut.some((w) => w.length > 30)) {
      return showError("Use 30 characters or fewer for each word or phrase. Then try again.", f.exclude);
    }

    // A text field, not type=number: the mouse wheel cannot change it by accident.
    // The first number counts: "about 25k", "£25,000", "25-30k". "25k" and "25" mean £25,000 a year.
    const m = f.min_salary.value.replace(/[£,\s]/g, "").toLowerCase().match(/(\d+(?:\.\d+)?)(k?)/);
    let salary = m ? parseFloat(m[1]) : NaN;
    // "25" means 25k; 100 to 999 is likely a day rate: keep it, so it filters nothing
    if (m && (m[2] || salary < 100)) salary = salary * 1000;
    salary = Math.round(salary);
    // subscribers.py ignores 500000 or more, and text with no number gives
    // NaN: say so, or the person thinks that the filter is on.
    if (f.min_salary.value.trim() && !(salary > 0 && salary < 500000)) {
      return showError("Enter your lowest salary for 1 year as a number, like 25000 or 25k.", f.min_salary);
    }
    const prefs = {
      first_name: f.first_name.value.trim().slice(0, 40),
      situation: f.situation.value,
      level: form.querySelector("input[name=level]:checked").value,
      skills: f.skills.value.trim().slice(0, 200),
      exclude: f.exclude.value.trim().slice(0, 160),
      wants: f.wants.value.trim().slice(0, 200),
      job_types: [...form.querySelectorAll("input[name=job_types]:checked")].map((x) => x.value),
      min_salary: Number.isFinite(salary) && salary > 0 ? salary : null,
      location: f.location.value.trim().slice(0, 60),
      radius: parseInt(f.radius.value, 10),
      remote: f.remote.checked,
      frequency: form.querySelector("input[name=frequency]:checked").value,
      tips: f.tips.checked,
    };

    if (!JSA.configured) {
      preview.textContent = "Preview mode: the database is not connected yet, so nothing was sent. Add your Supabase details to docs/config.js.";
      preview.classList.add("show");
      console.log("Would send:", prefs);
      return;
    }

    // aria-disabled, not disabled: a disabled button loses focus, so a
    // screen reader would not read "Sending…".
    sending = true;
    btn.setAttribute("aria-disabled", "true");
    btn.textContent = "Sending…";
    try {
      const res = await JSA.rpc("subscribe", { p_email: email, p_prefs: prefs, p_website: f.website.value });
      if (!res.ok) throw new Error(res.error || "unknown");
      form.hidden = true;
      const done = document.getElementById("done");
      document.getElementById("sent-to").textContent = email;
      // Back to the same form, with everything still filled in.
      document.getElementById("again").onclick = (ev) => {
        ev.preventDefault();
        done.hidden = true;
        form.hidden = false;
        f.email.focus();
        f.email.select();
      };
      done.hidden = false;
      failed = false;
      // The heading, not the whole block, so a screen reader reads it once.
      document.getElementById("done-h").focus();
    } catch (ex) {
      // A second failure must not look the same as the first.
      showError(MESSAGES[ex.message] || (failed ? "Something went wrong again. Try again in a few minutes."
                : "Something went wrong on my side. Try again in a minute."), ex.message === "invalid_email" ? f.email : null);
      failed = true;
    } finally {
      sending = false;
      btn.removeAttribute("aria-disabled");
      btn.textContent = "Send me job ads";
      // Focus on the button, near the message under it, unless the email
      // field has the error.
      if (!form.hidden && document.activeElement !== f.email) btn.focus();
    }
  });
})();
