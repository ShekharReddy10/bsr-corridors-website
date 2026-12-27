// BSR Corridors admin — small progressive enhancements (pages work without JS too).
(function () {
  "use strict";
  const $ = (sel, root = document) => root.querySelector(sel);

  // Computers & tablets: hide / show the side menu (button at the left of the header, or the [ key); remembered
  function toggleSide() {
    const closed = document.documentElement.classList.toggle("side-closed");
    try { localStorage.setItem("bsrSide", closed ? "closed" : "open"); } catch (err) { /* private mode */ }
  }
  document.addEventListener("click", (e) => { if (e.target.closest("[data-side-toggle]")) toggleSide(); });

  // Number tiles (Today, Properties…) count up to their value as the page opens
  if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
    document.querySelectorAll(".stat b").forEach((b) => {
      const text = b.textContent.trim();
      if (!/^\d{1,5}$/.test(text) || text === "0") return;
      const to = +text, t0 = performance.now(), ms = 650;
      b.dataset.count = text;
      b.style.minWidth = b.offsetWidth + "px";
      const step = (now) => {
        const p = Math.min(1, (now - t0) / ms), eased = 1 - Math.pow(1 - p, 3);
        b.textContent = String(Math.round(to * eased));
        if (p < 1) requestAnimationFrame(step); else b.textContent = text;
      };
      b.textContent = "0";
      requestAnimationFrame(step);
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key !== "[" || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.target.closest("input, textarea, select, [contenteditable]")) return;
    toggleSide();
  });
  // iPhone / iPad (Safari and Chrome — both Apple's engine): opening WhatsApp in the same tap as a form send switches
  // to WhatsApp and the send is dropped (Check out didn't happen). Only these are handled differently below;
  // Android and computers work as they always did.
  const IOS = /iPhone|iPad|iPod/i.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);  // iPad in desktop mode

  // A second tap while the first is still going (slow network) does nothing: the form's buttons are switched off for
  // a few seconds once it is really sent (after the other handlers, so the tapped button's value still goes along).
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (form.target === "whatsapp" || (form.method || "").toLowerCase() !== "post") return;
    setTimeout(() => {
      if (e.defaultPrevented) return;  // "Cancel" on a question, or a page script took over
      const btns = Array.from(form.querySelectorAll("button:not([type=button])"));
      btns.forEach((b) => { b.disabled = true; b.classList.add("is-busy"); });
      setTimeout(() => btns.forEach((b) => { b.disabled = false; b.classList.remove("is-busy"); }), 8000);
    }, 0);
  });
  window.addEventListener("pageshow", (e) => {  // back button: buttons work again
    if (e.persisted) document.querySelectorAll("button.is-busy").forEach((b) => { b.disabled = false; b.classList.remove("is-busy"); });
  });

  // "Remind next" (PG rent): each tap sends the next reminder not yet sent from this list (one WhatsApp each)
  document.addEventListener("click", (e) => {
    const btn = e.target.closest && e.target.closest("[data-remind-next]");
    if (!btn) return;
    const card = btn.closest(".card");
    // one reminder per resident: the first message form of each row
    const forms = Array.from(card.querySelectorAll(".stay-line")).map((r) => r.querySelector('form[target="whatsapp"]')).filter(Boolean);
    const form = forms.find((f) => !f.classList.contains("is-sent"));
    if (!form) { btn.textContent = "All reminded ✓"; btn.disabled = true; return; }
    form.classList.add("is-sent");
    form.querySelectorAll("button").forEach((b) => b.classList.add("is-sent"));
    form.requestSubmit();
    const left = forms.filter((f) => !f.classList.contains("is-sent")).length;
    btn.textContent = left ? `Remind next (${left} left)` : "All reminded ✓";
  });

  // Dates: the weekday shows next to every date box ("Sat 05-12"), so a wrong month or day is seen at once
  const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  const showDay = (input) => {
    // in the box's own label (never as an extra item in a row of buttons)
    const label = input.id && document.querySelector(`label[for="${input.id}"]`);
    if (!label) return;
    let tag = label.querySelector(".weekday");
    if (!tag) {
      tag = document.createElement("small");
      tag.className = "weekday muted";
      label.append(tag);
    }
    const d = input.valueAsDate;
    tag.textContent = d ? ` ${DAYS[d.getUTCDay()]} ${String(d.getUTCDate()).padStart(2, "0")}-${String(d.getUTCMonth() + 1).padStart(2, "0")}` : "";
  };
  document.querySelectorAll('input[type="date"]').forEach((i) => { if (i.value) showDay(i); });
  document.addEventListener("change", (e) => { if (e.target.matches && e.target.matches('input[type="date"]')) showDay(e.target); });

  // WhatsApp buttons tick themselves off when tapped (the Today page also remembers who was messaged today)
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest('a.btn[target="whatsapp"]');
    if (a) a.classList.add("is-sent");
  });

  // Confirm before submitting forms marked data-confirm="…"
  document.addEventListener("submit", (e) => {
    const msg = (e.submitter && e.submitter.dataset.confirm) || (e.target.dataset && e.target.dataset.confirm);
    if (msg && !window.confirm(msg)) { e.preventDefault(); return; }
    // Check in / out: open the welcome / departure message in WhatsApp in the same tap, in the "whatsapp"
    // tab (reused for every message, so WhatsApp Web isn't opened twice), while the form still goes through.
    const wa = e.target.dataset && e.target.dataset.waOpen;
    if (wa && document.documentElement.classList.contains("ui-glass") && /\/check-out\/?$/.test(new URL(e.target.action, location.href).pathname)) {
      // Glass look, Check out: the sheet opens; check out and make the invoice first, and only then WhatsApp — by
      // itself on Android / computers (or by tapping "Send on WhatsApp" if the browser holds it back); on iPhone
      // always by tapping "Send on WhatsApp", so nothing interrupts the check-out.
      e.preventDefault();
      const form = e.target;
      const sheet = stepsSheet(form);
      fetch(form.action, { method: "POST", body: new FormData(form), headers: { "X-Requested-With": "fetch" } })
        .then((r) => r.json())
        .then((d) => {
          if (!d.ok) { sheet.fail(); location.href = d.next; return; }
          sheet.done(d, d.next);
          if (d.wa && !IOS) {
            const win = window.open(d.wa, "whatsapp");
            if (win) setTimeout(() => { location.href = d.next; }, 2500);  // opened: the page moves on to the stay
            else sheet.waitForTap();
          } else if (d.wa) sheet.waitForTap();
          else setTimeout(() => { location.href = d.next; }, 1800);
        })
        .catch(() => { sheet.fail(); location.reload(); });
      return;
    }
    if (wa && IOS) {
      // iPhone (Safari and Chrome) jumps to WhatsApp and stops the page's own form send, so the check-out
      // was lost. Send it as a "keep-alive" request instead (finished even after the browser goes to the background),
      // then open WhatsApp in the same tap. Back in the browser, the stay page shows the result.
      e.preventDefault();
      const form = e.target;
      fetch(form.action, { method: "POST", body: new FormData(form), credentials: "same-origin", keepalive: true })
        .then((r) => { location.href = r.url || location.href; })
        .catch(() => form.submit());
      window.open(wa, "whatsapp");
      return;
    }
    if (wa && /\/check-out\/?$/.test(new URL(e.target.action, location.href).pathname)) {
      // Check out (Android, computer): check out and make the invoice first, then open the departure message, so
      // WhatsApp opens only once the invoice (and its link in the message) is ready. The WhatsApp tab is opened in
      // the tap itself (browsers block it later) with a "please wait", and pointed at the message when it's done.
      e.preventDefault();
      const form = e.target;
      const text = form.dataset.busy || "Checking out…";
      const win = window.open("", "whatsapp");
      try {
        if (win && win.document && !win.document.body.childElementCount) {
          win.document.title = "WhatsApp";
          win.document.body.innerHTML = '<p style="font:16px system-ui,sans-serif;text-align:center;margin-top:30vh;padding:0 16px">' +
            text.replace(/[<>&]/g, "") + "<br><small style=\"color:#667\">WhatsApp opens when it’s ready.</small></p>";
        }
      } catch (_) { /* the WhatsApp tab already shows WhatsApp Web: leave it */ }
      const sheet = document.documentElement.classList.contains("ui-glass") ? stepsSheet(form) : null;
      if (!sheet) busy(text, false);
      fetch(form.action, { method: "POST", body: new FormData(form), headers: { "X-Requested-With": "fetch" } })
        .then((r) => r.json())
        .then((d) => {
          if (sheet) { if (d.ok) sheet.done(d); else sheet.fail(); }
          if (d.ok && d.wa && win) win.location.href = d.wa;
          else if (win) { try { if (!win.location.href.startsWith("https://web.whatsapp")) win.close(); } catch (_) { /* WhatsApp Web open */ } }
          setTimeout(() => { location.href = d.next; }, sheet && d.ok ? 2200 : 0);  // the sheet shows what was done
        })
        .catch(() => { if (win) { try { win.close(); } catch (_) {} } location.reload(); });
      return;
    }
    if (wa) window.open(wa, "whatsapp");
    if (e.target.dataset && e.target.dataset.busy) busy(e.target.dataset.busy, false);  // the page itself moves on to the result
  });

  // Glass look, Check out: a sheet (a drawer on phones, a popup on computers) that ticks off each step — checked out,
  // invoice ready, opening WhatsApp — with a green "Send on WhatsApp" button in case WhatsApp didn't open by itself.
  function stepsSheet(form) {
    const esc = (t) => String(t || "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    const d = form.dataset, invoice = /invoice/i.test(d.busy || "");
    const el = document.createElement("div");
    el.className = "steps-sheet";
    el.innerHTML = `<div class="steps-box" role="dialog" aria-modal="true" aria-labelledby="steps-title">
      <div class="steps-head"><span class="steps-room">${esc(d.room)}</span><div><h2 id="steps-title">Checking out ${esc(d.guest || "")}</h2>
        <small>${esc(d.sub)}</small></div></div>
      <ol aria-live="polite">
        <li class="now" data-step="out"><i></i><span><b>Checking out</b><small>Freeing the room</small></span></li>
        ${invoice ? '<li class="now" data-step="inv"><i></i><span><b>Making the invoice</b><small>Saving it in Google Drive</small></span></li>' : ""}
        <li class="wa" data-step="wa"><i></i><span><b>WhatsApp</b><small>Opens with the thank-you message once the rest is done</small></span></li>
      </ol>
      <a class="steps-send" aria-disabled="true" target="whatsapp" rel="noopener">Send on WhatsApp</a>
      <p class="steps-note">WhatsApp opens on its own once the invoice is ready.</p></div>`;
    document.body.append(el);
    const step = (k) => el.querySelector(`[data-step="${k}"]`);
    const say = (k, title, small) => { const li = step(k); if (!li) return; li.querySelector("b").textContent = title; li.querySelector("small").textContent = small; };
    return {
      done(r, next) {
        const out = step("out"); out.className = "done";
        say("out", "Checked out", `Room ${r.room || d.room} is free${r.at ? " · " + r.at : ""}`);
        const inv = step("inv");
        if (r.invoice) {
          if (!inv) step("wa").insertAdjacentHTML("beforebegin", '<li data-step="inv"><i></i><span><b></b><small></small></span></li>');
          const li = step("inv"); li.className = r.invoice.saved === "failed" ? "warn" : "done";
          say("inv", `Invoice ${r.invoice.no} ready`, r.invoice.saved === "saved" ? "Saved in Google Drive" : r.invoice.saved === "failed"
            ? "Made, but not saved to Google Drive — try Update invoice later" : "Made (Google Drive isn’t connected)");
          li.insertAdjacentHTML("beforeend", `<a class="steps-view" href="${esc(r.invoice.url)}" target="_blank" rel="noopener">View</a>`);
        } else if (inv) inv.remove();
        const send = el.querySelector(".steps-send"), wa = step("wa");
        if (r.wa) {
          wa.className = "wa now"; say("wa", "Opening WhatsApp", "Thank-you message with the invoice link");
          send.href = r.wa; send.removeAttribute("aria-disabled");
        } else { wa.remove(); send.remove(); el.querySelector(".steps-note").textContent = "No WhatsApp message to send for this guest."; }
        if (next) {
          el.querySelector(".steps-box").insertAdjacentHTML("beforeend", `<a class="steps-done" href="${esc(next)}">Done</a>`);
          send.addEventListener("click", () => setTimeout(() => { location.href = next; }, 1200));  // after sending: the stay page
        }
      },
      waitForTap() {
        const wa = step("wa");
        if (wa) { wa.className = "wa ready"; say("wa", "Ready to send on WhatsApp", "Tap the green button — the thank-you message with the invoice link"); }
        el.querySelector(".steps-note").textContent = "Tap “Send on WhatsApp”, then check the message and send it.";
      },
      fail() { el.remove(); },
    };
  }

  // Record payment (stay page): record it, then open the "Payment done" thanks in WhatsApp with the amount. The
  // WhatsApp tab is opened in the tap itself (browsers block it later) and pointed at the message once the payment
  // is saved, so the message shows the new paid / balance. Without JS the form posts normally.
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (IOS || !form.matches || !form.matches("form[data-pay-wa]") || e.defaultPrevented) return;  // iPhone: posts normally, then "Send"
    e.preventDefault();
    const win = window.open("", "whatsapp");
    busy("Recording the payment…", false);
    fetch(form.action, { method: "POST", body: new FormData(form), headers: { "X-Requested-With": "fetch" } })
      .then((r) => r.json())
      .then((d) => {
        if (d.wa && win) win.location.href = d.wa;
        else if (win) win.close();
        location.href = location.pathname + "#payment";
        location.reload();
      })
      .catch(() => { if (win) win.close(); form.removeAttribute("data-pay-wa"); form.submit(); });
  });

  // Extend stay: extend it, then open the "Stay extended" message (new dates, amount, total to pay) in WhatsApp in the
  // same tap. If there's something to choose or fix (another room, a wrong date), the form is sent again normally
  // so the page shows it — nothing was changed by the first try.
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (IOS || !form.matches || !form.matches("form[data-extend-wa]") || e.defaultPrevented) return;  // iPhone: posts normally, then "Send"
    e.preventDefault();
    const win = window.open("", "whatsapp");
    busy(form.dataset.busyText || "Extending the stay…", false);
    fetch(form.action || location.href, { method: "POST", body: new FormData(form), headers: { "X-Requested-With": "fetch" } })
      .then((r) => r.json())
      .then((d) => {
        if (!d.ok) throw new Error("show the page");
        if (d.wa && win) win.location.href = d.wa;
        else if (win) win.close();
        location.href = d.next;
      })
      .catch(() => { if (win) win.close(); form.removeAttribute("data-extend-wa"); form.submit(); });
  });

  // "Generating the invoice…": shown while Check out / a message with the invoice link makes the invoice (a few
  // seconds — it's saved in Google Drive). A message opens WhatsApp in another tab/app, so this page then reloads
  // to show the invoice as generated.
  // The loader: the property's logo with a ring turning around it, and what is happening.
  let busyEl, busyTimer = null;
  function busy(text, reloadAfter) {
    clearTimeout(busyTimer);
    busyTimer = null;
    if (!busyEl) {
      busyEl = document.createElement("div");
      busyEl.className = "busy-overlay";
      busyEl.setAttribute("role", "status");
      busyEl.setAttribute("aria-live", "polite");
      const icon = document.body.dataset.icon || "/static/img/icon.png";
      busyEl.innerHTML = '<div class="busy-box"><span class="busy-logo" aria-hidden="true"><img alt=""><span class="busy-ring">' +
        '</span></span><span class="busy-text"></span></div>';
      const img = busyEl.querySelector("img");
      img.addEventListener("error", () => { if (!img.src.endsWith(icon)) img.src = icon; });  // logo unavailable
      img.src = document.body.dataset.logo || icon;
      document.body.append(busyEl);
    }
    busyEl.querySelector(".busy-text").textContent = text || "Please wait…";
    busyEl.hidden = false;
    if (reloadAfter) setTimeout(() => location.reload(), 6000);
  }
  function unbusy() {
    clearTimeout(busyTimer);
    busyTimer = null;
    if (busyEl) busyEl.hidden = true;
  }
  // Only when it takes a moment: quick answers never flash the loader.
  let busyGiveUp = null;
  function busySoon(text, ms) {
    clearTimeout(busyTimer);
    clearTimeout(busyGiveUp);
    busyTimer = setTimeout(() => {
      busy(text, false);
      busyGiveUp = setTimeout(unbusy, 30000);  // e.g. a download: the page stays, so don't keep the loader up
    }, ms === undefined ? 250 : ms);
  }
  window.app = Object.assign(window.app || {}, { busy, unbusy, busySoon });
  // The property's logo in the header: if it can't be loaded (Drive unreachable), the BSR icon instead.
  document.querySelectorAll("img.brand-logo").forEach((img) => {
    const icon = document.body.dataset.icon;
    const fallback = () => { if (icon && !img.src.endsWith(icon)) img.src = icon; };
    if (img.complete && !img.naturalWidth) fallback();
    else img.addEventListener("error", fallback);
  });
  window.addEventListener("pageshow", unbusy);  // back button
  document.addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a[data-busy]");
    if (a) busy(a.dataset.busy, a.target === "whatsapp");
  });

  // Every button that sends a form (save, check in, record, move out…) shows the loader until the next page comes —
  // unless the form opens elsewhere (WhatsApp, a PDF in a new tab) or was cancelled at "Are you sure?".
  document.addEventListener("submit", (e) => {
    const form = e.target;
    if (e.defaultPrevented || !form.matches || form.dataset.busy || form.matches("[data-no-busy]")) return;
    if (e.submitter && e.submitter.matches("[data-no-busy]")) return;  // e.g. Download: the page stays
    const method = ((e.submitter && e.submitter.getAttribute("formmethod")) || form.getAttribute("method") || "").toLowerCase();
    if (method === "dialog") return;  // Cancel / Close in a popup: it only closes, nothing loads
    const target = (e.submitter && e.submitter.getAttribute("formtarget")) || form.getAttribute("target");
    if (target && target !== "_self") return;
    const label = (e.submitter && (e.submitter.dataset.busyText || e.submitter.textContent.trim())) || "";
    const get = (form.getAttribute("method") || "get").toLowerCase() === "get";
    const text = form.dataset.busyText || (get ? "Loading…" : (label && label.length < 30 ? label + "…" : "Saving…"));
    setTimeout(() => { if (!e.defaultPrevented) busySoon(text); }, 0);  // after any other handler took it over
  });

  // Going to another page of the app: the loader if the page takes a moment (e.g. the server waking up).
  document.addEventListener("click", (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const a = e.target.closest && e.target.closest("a[href]");
    if (!a || a.dataset.busy || a.matches("[data-no-busy], [download], [data-photo], [data-share-pdf]")) return;
    if (a.target && a.target !== "_self") return;
    const href = a.getAttribute("href");
    if (!href || href.startsWith("#") || href.startsWith("javascript:")) return;
    let url;
    try { url = new URL(a.href, location.href); } catch (err) { return; }
    if (url.origin !== location.origin || (url.pathname === location.pathname && url.search === location.search)) return;
    if (/\.(pdf|xlsx|csv|zip|json|gz)$|\/(receipt|invoice|export|download)\b/i.test(url.pathname)) return;  // files
    setTimeout(() => { if (!e.defaultPrevented) busySoon("Loading…", 400); }, 0);  // the photo viewer etc. stay here
  });

  // htmx parts of a page (when they're used): the loader if the answer takes a moment.
  document.addEventListener("htmx:beforeRequest", () => busySoon("Loading…", 400));
  document.addEventListener("htmx:afterRequest", unbusy);

  // Keep the server awake while this page is open: Render's free plan puts it to sleep after 15 minutes without
  // requests, and waking takes ~50 s. If the page hasn't talked to the server for 10 minutes (left idle), send a
  // quiet ping — the page itself is never reloaded, so nothing being typed is lost.
  const AWAKE_MS = 10 * 60 * 1000;
  let lastContact = Date.now();
  document.addEventListener("htmx:afterRequest", () => { lastContact = Date.now(); });
  setInterval(() => {
    if (Date.now() - lastContact < AWAKE_MS) return;
    lastContact = Date.now();
    fetch("/healthz/", { cache: "no-store" }).catch(() => {});
  }, 60 * 1000);

  // File viewer: ID files, receipts and documents open in the page — photos (tap to zoom), PDFs and videos — with
  // ‹ › / arrow keys / swipe between the files in the same group. Other files (and phones' PDFs) get an Open button.
  // Without JS the links still open the file in a new tab.
  let viewer, shown = [], at = 0;
  const preloaded = new Map();
  const kindOf = (a) => a.dataset.kind || "image";
  const preload = (a) => {
    if (a && kindOf(a) === "image" && !preloaded.has(a.href)) { const i = new Image(); i.src = a.href; preloaded.set(a.href, i); }
  };
  const showPhoto = () => {
    const a = shown[at], kind = kindOf(a);
    const stage = viewer.querySelector(".viewer-stage"), img = viewer.querySelector("img"), status = viewer.querySelector(".viewer-status");
    stage.querySelectorAll("iframe, video, .viewer-file").forEach((el) => el.remove());
    // Clear the previous file first: files come from Google Drive and take a moment.
    img.hidden = true;
    img.classList.remove("zoomed");
    img.removeAttribute("src");
    status.hidden = false;
    const openButton = (text) => {
      status.hidden = true;
      const box = document.createElement("div");
      box.className = "viewer-file";
      box.innerHTML = `<p>${text}</p><a class="btn btn-primary" target="_blank" rel="noopener"></a>`;
      box.querySelector("a").href = a.href;
      box.querySelector("a").textContent = kind === "pdf" ? "Open the PDF" : "Open / download";
      stage.append(box);
    };
    if (kind === "image") {
      status.textContent = "Loading…";
      img.onload = () => { if (img.src === a.href) { img.hidden = false; status.hidden = true; } };
      img.onerror = () => { if (img.src === a.href) openButton("This file can’t be shown here."); };
      img.src = a.href;
    } else if (kind === "pdf" && !MOBILE_VIEW) {
      status.textContent = "Loading the PDF…";
      const frame = document.createElement("iframe");
      frame.title = a.title || "PDF";
      frame.addEventListener("load", () => { status.hidden = true; });
      frame.src = a.href;
      stage.append(frame);
    } else if (kind === "video") {
      status.textContent = "Loading the video…";
      const video = document.createElement("video");
      video.controls = true;
      video.playsInline = true;
      video.preload = "metadata";
      video.addEventListener("loadedmetadata", () => { status.hidden = true; });
      video.addEventListener("error", () => { video.remove(); openButton("This video can’t play here."); });
      video.src = a.href;
      stage.append(video);
    } else {
      openButton(kind === "pdf" ? "PDF" : "This file opens outside the app.");
    }
    if (shown.length > 1) { preload(shown[(at + 1) % shown.length]); preload(shown[(at - 1 + shown.length) % shown.length]); }
    viewer.querySelector(".viewer-title").textContent = a.title || a.textContent.trim();
    viewer.querySelector(".viewer-count").textContent = shown.length > 1 ? `${at + 1} / ${shown.length}` : "";
    viewer.querySelectorAll(".viewer-nav").forEach((b) => { b.hidden = shown.length < 2; });
  };
  const MOBILE_VIEW = /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);  // phones show PDFs outside
  const step = (d) => { if (shown.length > 1) { at = (at + d + shown.length) % shown.length; showPhoto(); } };
  const makeViewer = () => {
    viewer = document.createElement("dialog");
    viewer.className = "photo-viewer";
    viewer.innerHTML = `<div class="viewer-bar"><span class="viewer-title"></span><span class="viewer-count"></span>
        <a class="viewer-open" target="_blank" rel="noopener" title="Open in a new tab">↗</a>
        <button type="button" class="viewer-close" aria-label="Close">×</button></div>
      <div class="viewer-stage"><img alt="Photo" hidden><p class="viewer-status"></p></div>
      <button type="button" class="viewer-nav viewer-prev" aria-label="Previous file">‹</button>
      <button type="button" class="viewer-nav viewer-next" aria-label="Next file">›</button>`;
    document.body.append(viewer);
    viewer.querySelector(".viewer-close").addEventListener("click", () => viewer.close());
    viewer.querySelector(".viewer-prev").addEventListener("click", () => step(-1));
    viewer.querySelector(".viewer-next").addEventListener("click", () => step(1));
    viewer.querySelector(".viewer-open").addEventListener("click", (e) => { e.currentTarget.href = shown[at].href; });
    const img = viewer.querySelector("img");
    img.addEventListener("click", () => img.classList.toggle("zoomed"));
    viewer.addEventListener("click", (e) => { if (e.target === viewer || e.target.classList.contains("viewer-stage")) viewer.close(); });
    viewer.addEventListener("keydown", (e) => {
      if (e.key === "ArrowLeft") step(-1);
      if (e.key === "ArrowRight") step(1);
    });
    let x0 = null;
    viewer.addEventListener("touchstart", (e) => {
      const onMedia = e.target.closest && e.target.closest("video, iframe");
      x0 = e.touches.length === 1 && !img.classList.contains("zoomed") && !onMedia ? e.touches[0].clientX : null;
    }, { passive: true });
    viewer.addEventListener("touchend", (e) => {
      if (x0 === null) return;
      const dx = e.changedTouches[0].clientX - x0;
      if (Math.abs(dx) > 50) step(dx < 0 ? 1 : -1);
      x0 = null;
    });
    viewer.addEventListener("close", () => {
      viewer.querySelector("img").removeAttribute("src");
      viewer.querySelectorAll("iframe, video, .viewer-file").forEach((el) => el.remove());  // stops a playing video
      preloaded.clear();
    });
  };
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[data-viewer]");
    if (!a || e.ctrlKey || e.metaKey || e.shiftKey || !window.HTMLDialogElement) return;
    e.preventDefault();
    if (!viewer) makeViewer();
    const seen = new Set();
    shown = Array.from(document.querySelectorAll(`a[data-viewer="${a.dataset.viewer}"]`))
      .filter((l) => !seen.has(l.href) && seen.add(l.href));
    at = Math.max(0, shown.findIndex((l) => l.href === a.href));
    showPhoto();
    viewer.showModal();
  });

  // Choosing ID files: each person's "+ Upload Aadhaar file" adds to that person's list (remove any, add more); one
  // "Upload all" at the bottom sends everyone's files together.
  const fmtSize = (n) => (n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB");
  const MAX_FILE = 25 * 1048576, MAX_TOTAL = 60 * 1048576, MAX_FILES = 20;
  document.querySelectorAll("form[data-stage]").forEach((form) => {
    const inputs = Array.from(form.querySelectorAll("[data-stage-input]"));
    if (!inputs.length || typeof DataTransfer === "undefined") return;
    let bar = form.querySelector("[data-stage-bar]");
    if (!bar) { bar = document.createElement("div"); bar.className = "stage-actions"; bar.hidden = true; form.append(bar); }
    const slots = inputs.map((input) => {
      const line = input.closest(".idp-line") || form;
      return { input, list: line.querySelector("[data-stage-list]"), picked: [] };
    }).filter((x) => x.list);
    const render = () => {
      let count = 0, total = 0, tooBig = false;
      slots.forEach((slot) => {
        const dt = new DataTransfer();
        slot.picked.forEach((f) => dt.items.add(f));
        slot.input.files = dt.files;
        slot.list.hidden = slot.picked.length === 0;
        slot.list.querySelectorAll("a[href^='blob:']").forEach((a) => URL.revokeObjectURL(a.href));
        slot.list.innerHTML = "";
        slot.picked.forEach((f, i) => {
          count += 1; total += f.size; tooBig = tooBig || f.size > MAX_FILE;
          const row = document.createElement("div");
          row.className = "stage-item" + (f.size > MAX_FILE ? " is-bad" : "");
          row.innerHTML = `<span class="stage-icon"></span><span class="stage-name"></span>
            <small class="muted"></small><button type="button" class="btn btn-ghost btn-sm" aria-label="Remove">×</button>`;
          // the photo itself (tap: see it large) — check it's the right file before Upload all
          if (window.appPickTile) row.querySelector(".stage-icon").append(window.appPickTile(f, "stage"));
          row.querySelector(".stage-name").textContent = f.name;
          row.querySelector("small").textContent = fmtSize(f.size) + (f.size > MAX_FILE ? " — over 25 MB" : "");
          row.querySelector("button").addEventListener("click", () => { slot.picked.splice(i, 1); render(); });
          slot.list.append(row);
        });
      });
      const problem = tooBig ? "Remove the files over 25 MB."
        : count > MAX_FILES ? `Up to ${MAX_FILES} files at a time.`
        : total > MAX_TOTAL ? "Together over 60 MB — upload in two goes." : "";
      bar.hidden = count === 0;
      bar.innerHTML = `<button class="btn btn-primary">Upload all (${count})</button>
        <button type="button" class="btn btn-ghost btn-sm" data-stage-clear>Clear</button><small class="stage-problem"></small>`;
      bar.querySelector(".stage-problem").textContent = problem;
      bar.querySelector("button.btn-primary").disabled = Boolean(problem);
      bar.querySelector("[data-stage-clear]").addEventListener("click", () => { slots.forEach((x) => { x.picked = []; }); render(); });
    };
    slots.forEach((slot) => slot.input.addEventListener("change", () => {
      const added = Array.from(slot.input.files).filter((f) => !slot.picked.some((p) => p.name === f.name && p.size === f.size));
      slot.picked = slot.picked.concat(added);
      render();
    }));
  });

  // "Select all" for the earlier ID files.
  document.querySelectorAll("[data-check-all]").forEach((all) => all.addEventListener("change", () => {
    all.closest("form").querySelectorAll('input[type="checkbox"][name="photo"]').forEach((c) => { c.checked = all.checked; });
  }));

  // Close the mobile "More" sheet when tapping elsewhere
  document.addEventListener("click", (e) => {
    document.querySelectorAll("details.tab-more[open]").forEach((d) => { if (!d.contains(e.target)) d.open = false; });
  });

  // More sheet / property switcher open: the page behind is blurred (a layer under the header and tab bar);
  // tapping it closes the sheet
  const SHEETS = "details.tab-more[open], details.switcher[open]";
  let scrim = null;
  document.addEventListener("toggle", (e) => {
    if (!e.target.matches || !e.target.matches("details.tab-more, details.switcher")) return;
    if (e.target.matches(".switcher") && !e.target.querySelector(".switcher-sheet")) return;  // nothing to choose
    const open = [...document.querySelectorAll(SHEETS)].some((d) => !d.matches(".switcher") || d.querySelector(".switcher-sheet"));
    if (open && !scrim) {
      scrim = document.createElement("div");
      scrim.className = "page-scrim";
      scrim.addEventListener("click", () => document.querySelectorAll(SHEETS).forEach((d) => { d.open = false; }));
      document.body.append(scrim);
    } else if (!open && scrim) { scrim.remove(); scrim = null; }
  }, true);
  // Back to a page kept in memory (e.g. after picking another property): the sheet it was left open with is closed
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) document.querySelectorAll(SHEETS).forEach((d) => { d.open = false; });
  });

  const inr = (n) => "₹" + Math.round(n).toLocaleString("en-IN");

  // ── Extend page: quick +N night buttons and running total ──
  const ext = $(".extend-form");
  if (ext) {
    const date = ext.elements["new_check_out"];
    ext.querySelectorAll("[data-set-date]").forEach((b) => b.addEventListener("click", () => {
      date.value = b.dataset.setDate;
      ext.querySelectorAll("[data-set-date]").forEach((x) => x.setAttribute("aria-pressed", x === b));
      ext.elements["amount"].focus();
      summary();
    }));
    const nightsLine = () => {  // "+2 nights · until Fri 25-12" as soon as the date is picked
      const out = $("#extend-nights"), from = ext.dataset.checkOut;
      if (!out) return;
      const n = date.value && from ? Math.round((new Date(date.value) - new Date(from)) / 86400000) : 0;
      out.textContent = !date.value ? "" : n > 0
        ? `+${n} night${n === 1 ? "" : "s"} · until ${new Date(date.value).toLocaleDateString("en-GB", { weekday: "short", day: "2-digit", month: "2-digit", timeZone: "UTC" }).replace(",", "").replace("/", "-")}`
        : "Pick a date after the current check-out";
    };
    ["input", "change"].forEach((ev) => date.addEventListener(ev, nightsLine));
    nightsLine();
    const summary = () => {
      nightsLine();
      if (ext.dataset.total === "") { $("#extend-summary").textContent = "Amounts are hidden — unlock money to see the new total."; return; }
      const total = parseFloat(ext.dataset.total) + (parseFloat(ext.elements["amount"].value) || 0);
      const paid = parseFloat(ext.dataset.paid) + (parseFloat(ext.elements["paid_now"].value) || 0);
      $("#extend-summary").innerHTML = `New total <b>${inr(total)}</b> · Paid <b>${inr(paid)}</b> · Balance <b>${inr(total - paid)}</b>`;
    };
    ["amount", "paid_now"].forEach((n) => ext.elements[n].addEventListener("input", summary));
    summary();
  }

  // Room clash on the stay form: show the choices as a popup (CSS makes it a bottom drawer on phones).
  const clash = $("#clash");
  if (clash && clash.showModal) {
    clash.close();
    clash.showModal();
    clash.addEventListener("click", (e) => {
      if (e.target === clash || e.target.closest("[data-close-dialog]")) clash.close();  // tap outside / Close
    });
  }

  // WhatsApp on a computer: get the message first, copy it, then open WhatsApp Web in the one "whatsapp" tab. If
  // WhatsApp Web is already open (or installed as an app) it sometimes doesn't fill the message in — then Ctrl+V.
  // Phones open the WhatsApp app directly, as before (links work without JS too).
  const MOBILE = /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);
  let toastEl, toastTimer;
  function toast(html) {
    if (!toastEl) {
      toastEl = document.createElement("div");
      toastEl.className = "wa-toast";
      toastEl.setAttribute("role", "status");
      document.body.append(toastEl);
    }
    toastEl.innerHTML = html;
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toastEl.hidden = true; }, 9000);
  }
  function openWhatsApp(url, init, fallback, after) {
    busySoon("Preparing the message…");
    fetch(url, Object.assign({ headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" }, init))
      .then((r) => ((r.headers.get("content-type") || "").includes("json") ? r.json() : Promise.reject(r)))
      .finally(unbusy)
      .then((d) => {
        const go = () => {
          const win = window.open(d.url, "whatsapp");
          if (!win) toast(`<a class="btn btn-primary btn-sm" href="${d.url}" target="whatsapp">Open WhatsApp</a>`);
        };
        const copied = d.text && navigator.clipboard ? navigator.clipboard.writeText(d.text) : Promise.reject();
        copied.then(() => { toast("Message copied — if WhatsApp doesn’t fill it in, press <b>Ctrl+V</b> in the chat. WhatsApp Web shows a QR code? On the desk phone: WhatsApp → <b>Linked devices</b> → Link a device, and scan it once."); go(); }, go)
          .then(() => { if (after) setTimeout(after, 1500); });
      })
      .catch(fallback);
  }
  if (!MOBILE) {
    document.addEventListener("click", (e) => {
      const a = e.target.closest && e.target.closest('a[target="whatsapp"]');
      if (!a || !/\/stays\/\d+\/whatsapp\//.test(a.pathname) || e.ctrlKey || e.metaKey || e.shiftKey) return;
      e.preventDefault();
      openWhatsApp(a.href, {}, () => window.open(a.href, "whatsapp"));
    });
    document.addEventListener("submit", (e) => {
      const form = e.target;
      if (e.defaultPrevented || form.target !== "whatsapp") return;
      e.preventDefault();
      if (form.method.toLowerCase() === "post") {
        // Then reload, e.g. for the "Payment links" list on the stay page.
        openWhatsApp(form.action, { method: "POST", body: new FormData(form) }, () => location.reload(), () => location.reload());
      } else {
        const url = form.action + "?" + new URLSearchParams(new FormData(form)).toString();
        openWhatsApp(url, {}, () => window.open(url, "whatsapp"));
      }
    });
  }

  // Message all in-house guests: "Send to next guest" opens the next chat; each opened chat is ticked off.
  const bulk = $("#wa-bulk");
  if (bulk) {
    const links = Array.from(bulk.querySelectorAll("[data-wa-send]"));
    const next = $("#wa-next");
    const refresh = () => {
      const left = links.filter((a) => !a.classList.contains("is-sent"));
      if (!next) return;
      next.disabled = !left.length;
      next.textContent = left.length
        ? `Send to ${left[0].dataset.name} (${links.length - left.length + 1} of ${links.length})`
        : `All ${links.length} sent ✓`;
    };
    links.forEach((a) => a.addEventListener("click", () => {
      a.classList.add("is-sent");
      a.textContent = "Opened ✓";
      setTimeout(refresh);
    }));
    if (next) next.addEventListener("click", () => { const a = links.find((x) => !x.classList.contains("is-sent")); if (a) a.click(); });
    refresh();
  }

  const form = $(".stay-form");
  if (!form) return;

  const f = (name) => form.elements[name];

  // ── Foreign national fields ──
  const foreign = $("#foreign");
  const toggleForeign = () => {
    const n = (f("g-nationality").value || "").trim().toLowerCase();
    foreign.hidden = !n || n === "indian" || n === "india";
  };
  f("g-nationality").addEventListener("input", toggleForeign);
  toggleForeign();

  // ── Monthly (open-ended) stays: show rent & deposit, check-out optional ──
  const kind = f("s-kind");
  const monthly = $("#monthly-fields");
  const syncKind = () => {
    const isMonthly = kind.value === "monthly";
    monthly.hidden = !isMonthly;
    const lbl = form.querySelector('label[for="id_s-check_out"]');
    if (lbl) lbl.firstChild.textContent = isMonthly ? "Check out (leave empty until they leave) " : "Check out ";
  };
  kind.addEventListener("change", () => {
    if (kind.value === "monthly") f("s-check_out").value = "";  // open-ended until they leave
    syncKind();
    update();
  });
  syncKind();

  // ── Online bookings (Airbnb etc.) need a host ──
  const source = f("s-source");
  if (source) {
    // Online bookings need a host: mark the Host label required.
    const hostLabel = form.querySelector('label[for="id_s-host"]');
    const star = document.createElement("span");
    star.className = "req";
    star.setAttribute("aria-hidden", "true");
    star.textContent = " *";
    const syncSource = () => {
      const online = !["walk_in", "direct", ""].includes(source.value);
      if (hostLabel) { if (online) hostLabel.append(star); else star.remove(); }
    };
    source.addEventListener("change", syncSource);
    syncSource();
  }

  // ── Other guests: one row per guest beyond the first ──
  const guestsInput = f("s-num_guests");
  const rows = Array.from(document.querySelectorAll(".other-guest"));
  const syncRows = () => {
    const wanted = Math.max(0, (parseInt(guestsInput.value, 10) || 1) - 1);
    rows.forEach((r, i) => { r.hidden = i >= wanted; });
    const none = $("#other-guests-none");
    if (none) none.hidden = wanted > 0;
  };
  guestsInput.addEventListener("input", syncRows);
  syncRows();

  // ── Nights / total / balance ──
  const ci = f("s-check_in"), co = f("s-check_out");
  const update = () => {
    const a = ci.valueAsDate, b = co.valueAsDate;
    const nights = a && b ? Math.round((b - a) / 86400000) : 0;
    const total = parseFloat(f("s-total_amount").value) || 0;
    const paid = parseFloat(f("s-amount_paid").value) || 0;
    $("#nights-line").textContent = nights > 0 ? `${nights} night${nights === 1 ? "" : "s"}` : (a && b ? "Check-out must be after check-in" : "");
    $("#total-line").innerHTML = `Total <b>${inr(total)}</b> · Paid <b>${inr(paid)}</b> · Balance <b>${inr(total - paid)}</b>`;
  };
  ci.addEventListener("change", () => {
    if (ci.value && kind.value !== "monthly" && (!co.value || co.value <= ci.value)) {
      const d = ci.valueAsDate; d.setUTCDate(d.getUTCDate() + 1); co.valueAsDate = d;
    }
    co.min = ci.value;
    update();
  });
  ["s-check_out", "s-total_amount", "s-amount_paid"].forEach((n) => f(n).addEventListener("input", update));

  // ── Editing a stay's dates: type the amount for the nights added (or taken off); the total follows ──
  const change = $("#nights-change");
  if (change) {
    const amountIn = $("#nights-change-amount"), totalIn = f("s-total_amount");
    const base = parseFloat(change.dataset.total) || 0;
    const days = (x, y) => Math.round((new Date(y) - new Date(x)) / 86400000);
    const was = days(change.dataset.in, change.dataset.out);
    let applied = false;
    const sync = () => {
      const now = ci.value && co.value && kind.value !== "monthly" ? days(ci.value, co.value) : 0;
      const diff = now > 0 ? now - was : 0;
      change.hidden = diff === 0;
      if (diff === 0) {
        if (applied) { totalIn.value = Math.round(base); applied = false; update(); }
        return;
      }
      const n = Math.abs(diff), nights = `${n} night${n === 1 ? "" : "s"}`;
      $("#nights-change-label").textContent = diff > 0 ? `Amount for the ${nights} added ₹` : `Amount to take off for the ${nights} removed ₹`;
      const perNight = was > 0 ? base / was : 0;
      amountIn.placeholder = perNight ? String(Math.round(perNight * n)) : "0";
      $("#nights-change-note").textContent = `${was} → ${now} nights. Was ${inr(base)}` + (perNight ? ` (${inr(perNight)} a night)` : "") + " — the total below is filled in.";
      if (amountIn.value === "" && applied) { totalIn.value = Math.round(base); applied = false; update(); }
      if (amountIn.value !== "") {
        totalIn.value = Math.max(0, Math.round(base + Math.sign(diff) * (parseFloat(amountIn.value) || 0)));
        applied = true;
        update();
      }
    };
    amountIn.addEventListener("input", sync);
    ["change", "input"].forEach((ev) => [ci, co].forEach((x) => x.addEventListener(ev, () => setTimeout(sync, 0))));
    totalIn.addEventListener("input", () => { applied = false; });  // typed by hand: leave it
    sync();
  }

  // ── Rate per room type (new bookings): total = nights × rate (Fri/Sat rate, extra guests), until typed by hand ──
  const ratesEl = $("#room-rates");
  if (ratesEl) {
    const rates = JSON.parse(ratesEl.textContent);
    const totalIn = f("s-total_amount");
    let typed = !!parseFloat(totalIn.value);
    totalIn.addEventListener("input", () => { typed = !!totalIn.value; });
    const fill = () => {
      const r = rates[f("s-room").value];
      if (typed || !r || kind.value === "monthly" || !ci.value || !co.value) return;
      let sum = 0;
      const extra = Math.max(0, (parseInt(guestsInput.value, 10) || 1) - r.included) * r.extra;
      for (let d = ci.valueAsDate; d < co.valueAsDate; d.setUTCDate(d.getUTCDate() + 1)) {
        const wd = d.getUTCDay();  // 5 Fri, 6 Sat
        sum += ((wd === 5 || wd === 6) && r.weekend ? r.weekend : r.rate) + extra;
      }
      if (sum > 0) { totalIn.value = Math.round(sum); update(); }
    };
    ["s-room", "s-check_in", "s-check_out", "s-num_guests", "s-kind"].forEach((n) => f(n) && f(n).addEventListener("change", fill));
    guestsInput.addEventListener("input", fill);
    fill();
  }
  update();

  // ── Rooms free for the chosen dates, in green beside "Room"; tap one to pick it ──
  const freeBox = $("#free-rooms");
  // Glass look: every room as a tile — free ones green (tap to pick), booked ones crossed out
  const tiles = document.documentElement.classList.contains("ui-glass") ? $("#room-tiles") : null;
  const freeCount = $("#free-count");
  const roomSel = f("s-room");
  const markTiles = () => tiles && tiles.querySelectorAll(".room-tile").forEach((t) => t.setAttribute("aria-pressed", String(t.dataset.id === roomSel.value)));
  function drawTiles(d) {
    tiles.textContent = "";
    (d.all || []).forEach((r) => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "room-tile";
      b.dataset.id = String(r.id);
      b.textContent = r.number;
      if (r.ac) b.insertAdjacentHTML("beforeend", '<i class="ac-mark" title="AC room"><svg width="9" height="9" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.8" stroke-linecap="round" aria-hidden="true"><path d="M12 2v20M4.2 6.5l15.6 9M4.2 17.5l15.6-9M9 3.5l3 2.5 3-2.5M9 20.5l3-2.5 3 2.5"/></svg>AC</i>');
      if (!r.free) { b.disabled = true; b.title = `Room ${r.number} is booked for these dates`; }
      b.addEventListener("click", () => {
        roomSel.value = String(r.id);
        roomSel.dispatchEvent(new Event("change", { bubbles: true }));
      });
      tiles.append(b);
    });
    freeCount.textContent = d.rooms.length ? ` ${d.rooms.length} free for these dates` : " none free for these dates";
    markTiles();
  }
  if (roomSel) roomSel.addEventListener("change", markTiles);
  // Glass look: the save bar shows what is being saved — room · nights · total
  const summary = $("#save-summary");
  if (summary) {
    const sumUp = () => {
      const opt = roomSel && roomSel.selectedOptions[0];
      const room = opt && roomSel.value ? opt.textContent.split(" — ")[0] : "";
      const a = ci.valueAsDate, b = co.valueAsDate;
      const n = a && b ? Math.round((b - a) / 86400000) : 0;
      const total = parseFloat(f("s-total_amount").value) || 0;
      summary.innerHTML = "";
      summary.append([room && `Room ${room}`, n > 0 && `${n} night${n === 1 ? "" : "s"}`].filter(Boolean).join(" · ") || "Pick the dates and a room");
      const big = document.createElement("b");
      big.textContent = total ? inr(total) : "";
      summary.append(big);
    };
    ["s-room", "s-check_in", "s-check_out", "s-total_amount", "s-kind"].forEach((n) => f(n) && ["input", "change"].forEach((ev) => f(n).addEventListener(ev, () => setTimeout(sumUp, 0))));
    sumUp();
  }
  if (freeBox) {
    let asked = "";
    const showFree = async () => {
      const key = `${ci.value}|${co.value}`;
      if (key === asked) return;
      asked = key;
      freeBox.textContent = "";
      if (tiles) { tiles.textContent = ""; freeCount.textContent = ""; }
      if (!ci.value || (co.value && co.value <= ci.value)) return;
      const q = new URLSearchParams({ check_in: ci.value, check_out: co.value });
      if (freeBox.dataset.stay) q.set("stay", freeBox.dataset.stay);
      try {
        const d = await (await fetch(`${freeBox.dataset.url}?${q}`, { headers: { Accept: "application/json" } })).json();
        if (key !== asked) return;
        if (tiles) drawTiles(d);
        if (!d.rooms.length) { freeBox.textContent = "no room free for these dates"; freeBox.classList.add("none"); return; }
        freeBox.classList.remove("none");
        freeBox.append("Free: ");
        d.rooms.forEach((r, i) => {
          const b = document.createElement("button");
          b.type = "button";
          b.textContent = r.number;
          b.title = `Pick room ${r.number}`;
          b.addEventListener("click", (e) => {
            e.preventDefault();
            const sel = f("s-room");
            sel.value = String(r.id);
            sel.dispatchEvent(new Event("change", { bubbles: true }));
          });
          freeBox.append(b);
          if (i < d.rooms.length - 1) freeBox.append(", ");
        });
      } catch (_) { asked = ""; }
    };
    ["change", "input"].forEach((ev) => { ci.addEventListener(ev, showFree); co.addEventListener(ev, showFree); });
    showFree();
  }

  // ── Returning guest, by phone number ──
  // New stay: their details fill in straight away. An existing stay (or a number already typed when the page opens):
  // nothing is overwritten — a "Use saved details" button puts the stay under them.
  const guestId = f("g-guest_id");
  const box = $("#returning");
  const phone = f("g-phone");
  const ownId = guestId.value;  // the guest this stay already has
  const FILLED = ["g-name", "g-address", "g-nationality", "g-visa_number", "g-visa_type", "g-arrival_in_india"];
  const passport = f("g-passport_number");
  const ownPassport = passport.placeholder;
  let timer, lastLookup = "", before = null;  // before: what the fields held until the saved details filled them

  const clearReturning = () => {
    if (before) {  // another number after all: back to what was there
      FILLED.forEach((n) => { f(n).value = before[n]; });
      before = null;
      passport.placeholder = ownPassport;
      toggleForeign();
    }
    guestId.value = ownId;
    box.hidden = true;
  };

  const show = (message, label, onClick, cls) => {
    const text = document.createElement("span");
    text.textContent = message + " ";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `btn btn-sm ${cls}`;
    btn.textContent = label;
    btn.addEventListener("click", onClick);
    box.replaceChildren(text, btn);
    box.hidden = false;
  };

  const useSaved = (g) => {
    if (!before) before = Object.fromEntries(FILLED.map((n) => [n, f(n).value]));
    // The room and dates already picked (from the calendar or Today) stay as they are.
    guestId.value = g.guest_id;
    f("g-name").value = g.name;
    f("g-address").value = g.address || (ownId ? before["g-address"] : "");
    f("g-nationality").value = g.nationality;
    f("g-visa_number").value = g.visa_number;
    f("g-visa_type").value = g.visa_type;
    f("g-arrival_in_india").value = g.arrival_in_india;
    passport.placeholder = g.passport_masked ? `Saved: ${g.passport_masked} — leave blank to keep` : "";
    toggleForeign();
    phone.closest(".field").classList.remove("has-error");
    phone.closest(".field").querySelectorAll(".error").forEach((e) => e.remove());
    const room = f("s-room") && f("s-room").value ? f("s-room").selectedOptions[0].textContent.split(" — ")[0] : "";
    show(`Returning guest: ${about(g)}. Details filled in${room ? ` — booking Room ${room}` : ""}. Edit anything that has changed.`,
      "Not them? Clear", () => {
        if (ownId) { clearReturning(); offer(g); return; }
        before = null;
        guestId.value = "";
        ["g-name", "g-address", "g-visa_number", "g-visa_type", "g-arrival_in_india"].forEach((n) => { f(n).value = ""; });
        f("g-name").focus();
        box.hidden = true;
      }, "btn-ghost");
  };
  const about = (g) => `${g.name} — ${g.stays} previous stay${g.stays === 1 ? "" : "s"}${g.last_stay ? ", last on " + g.last_stay : ""}`;
  const offer = (g) => show(`This number is already saved for ${about(g)}.`, "Use saved details", () => useSaved(g), "btn-primary");

  const lookup = async (ask) => {
    const digits = phone.value.replace(/\D/g, "");
    if (digits.length < 10) { clearReturning(); lastLookup = ""; return; }
    if (digits === lastLookup) return;
    lastLookup = digits;
    try {
      const res = await fetch(`${document.body.dataset.base || "/"}guests/lookup/?phone=${encodeURIComponent(phone.value)}`, { headers: { Accept: "application/json" } });
      const g = await res.json();
      if (digits !== lastLookup) return;  // the number changed meanwhile
      if (!g.found || String(g.guest_id) === ownId) { clearReturning(); return; }
      if (ownId || ask) offer(g); else useSaved(g);
    } catch (_) { lastLookup = ""; /* offline: just type the details */ }
  };
  phone.addEventListener("input", () => {
    if (phone.value.replace(/\D/g, "") !== lastLookup) clearReturning();
    clearTimeout(timer);
    timer = setTimeout(() => lookup(false), 350);
  });
  if (phone.value) lookup(true);  // e.g. the page came back with "already saved for …"
  phone.addEventListener("blur", () => lookup(false));
})();

// Share invoice PDF (phones): the share sheet sends the file itself, e.g. to the guest on WhatsApp.
// The PDF is fetched when the page loads, because phones only allow sharing straight after the tap.
(function () {
  var buttons = document.querySelectorAll("[data-share-pdf]");
  if (!buttons.length || !navigator.canShare) return;
  var probe;
  try { probe = new File([""], "x.pdf", { type: "application/pdf" }); } catch (e) { return; }
  if (!navigator.canShare({ files: [probe] })) return;
  buttons.forEach(function (btn) {
    var file = null;
    fetch(btn.dataset.sharePdf, { credentials: "same-origin" })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.blob(); })
      .then(function (blob) {
        file = new File([blob], btn.dataset.filename, { type: "application/pdf" });
        btn.hidden = false;
      })
      .catch(function () {});
    btn.addEventListener("click", function () {
      if (!file) return;
      navigator.share({ files: [file], title: btn.dataset.title }).catch(function (e) {
        if (e && e.name !== "AbortError") alert("Couldn’t share the invoice. Use Download instead.");
      });
    });
  });
})();

// Cluster item theme: live preview while picking (nothing is saved until "Save theme").
(() => {
  const picker = document.querySelector("[data-theme-picker]");
  if (!picker) return;
  const preview = picker.querySelector("[data-preview]");
  picker.addEventListener("change", (e) => {
    const choice = e.target.closest(".theme-choice");
    if (!choice || !preview) return;
    preview.style.setProperty("--p-accent", choice.dataset.accent);
    preview.style.setProperty("--p-dark", choice.dataset.dark);
  });
})();

// PG / co-living pages.
(() => {
  // PG move-in: returning resident by phone; the date-of-month only for a fixed due date.
  const pgForm = document.querySelector("form[data-pg-move-in]");
  if (pgForm) {
    const $ = (n) => pgForm.querySelector(`[name="${n}"]`);
    const phone = $("r-phone"), cycle = $("t-cycle"), rule = $("t-due_rule");
    const dayWrap = pgForm.querySelector(".due-day-wrap"), note = pgForm.querySelector("[data-returning]");
    const syncDue = () => { if (dayWrap) dayWrap.hidden = !(rule && rule.value === "fixed" && cycle.value === "monthly"); };
    if (cycle) cycle.addEventListener("change", syncDue);
    if (rule) rule.addEventListener("change", syncDue);
    syncDue();
    if (phone) phone.addEventListener("change", async () => {
      const digits = phone.value.replace(/\D/g, "");
      if (digits.length < 10) return;
      try {
        const r = await fetch(pgForm.dataset.lookup + "?phone=" + encodeURIComponent(phone.value));
        const d = await r.json();
        $("resident_id").value = d.found ? d.id : "";
        if (!d.found) { note.hidden = true; return; }
        const fill = { "r-name": d.name, "r-address": d.address, "r-id_type": d.id_type, "r-organisation": d.organisation,
          "r-occupation": d.occupation, "r-emergency_name": d.emergency_name, "r-emergency_relation": d.emergency_relation,
          "r-emergency_phone": d.emergency_phone, "r-vehicle": d.vehicle };
        for (const [k, v] of Object.entries(fill)) { const el = $(k); if (el && v && !el.value) el.value = v; }
        note.textContent = `Returning resident: ${d.name}` + (d.id_masked ? ` · ID ${d.id_masked} saved (leave ID empty to keep it)` : "") +
          (d.open ? ` · already ${d.open} — shift them instead` : "");
        note.hidden = false;
      } catch (e) { /* offline: they type the details */ }
    });
  }

  // PG move-out: the refund as you type (advance − unpaid rent − deductions).
  const settle = document.querySelector("form[data-settle]");
  if (settle) {
    const out = settle.querySelector("[data-settle-total]");
    const num = (v) => Number(String(v).replace(/[₹,\s]/g, "")) || 0;
    const calc = () => {
      let left = num(settle.dataset.deposit);
      settle.querySelectorAll("[data-settle-amount]").forEach((i) => { left -= num(i.value); });
      settle.querySelectorAll("[data-settle-add]").forEach((i) => { left += Math.min(num(i.value), num(i.dataset.max)); });
      const fmt = (n) => "₹" + Math.round(Math.abs(n)).toLocaleString("en-IN");
      out.textContent = fmt(left);
      const label = settle.querySelector("[data-settle-label]");
      if (label) label.textContent = left >= 0 ? "Refund" : "Still to be paid by the resident";
    };
    settle.addEventListener("input", calc);
    calc();
  }

  // Copy a text box (e.g. the vacancy message) to the clipboard.
  document.querySelectorAll("[data-copy]").forEach((btn) => btn.addEventListener("click", async () => {
    const box = document.querySelector(btn.dataset.copy);
    if (!box) return;
    try { await navigator.clipboard.writeText(box.value); } catch (e) { box.select(); document.execCommand("copy"); }
    const was = btn.textContent;
    btn.textContent = "Copied";
    setTimeout(() => { btn.textContent = was; }, 1500);
  }));

  // PG move-out: changing the date works the rent out again for that day.
  const reloadDay = document.querySelector("[data-reload-day]");
  if (reloadDay) reloadDay.addEventListener("change", () => {
    if (reloadDay.value) location.href = location.pathname + "?day=" + encodeURIComponent(reloadDay.value);
  });
})();

// File pickers open on photos and PDFs (on phones: the gallery, where WhatsApp's images are). "Video / other file"
// opens the same picker once with every kind of file.
document.addEventListener("click", (e) => {
  // "Video / other file" (any kind) or "PDF" (data-pick="application/pdf"): open the picker for that kind once.
  // Photos alone open the phone's photo picker, where many can be ticked at once; mixing photos and PDFs opens the
  // Files app instead, where one tap picks a single file and closes.
  const btn = e.target.closest("[data-any-file], [data-pick]");
  if (!btn) return;
  const input = (btn.closest(".idp-line") || btn.closest("form")).querySelector('input[type="file"]');
  if (!input) return;
  const accept = input.getAttribute("accept");
  if (btn.dataset.pick) input.setAttribute("accept", btn.dataset.pick); else input.removeAttribute("accept");
  const restore = () => { if (accept) input.setAttribute("accept", accept); };
  input.addEventListener("change", restore, { once: true });
  window.addEventListener("focus", () => setTimeout(restore, 800), { once: true });
  input.click();
});

// ── Tickets ──
(function () {
  "use strict";
  const FEED = "/properties/tickets/feed/";
  const POPUP = "/properties/tickets/popup/";

  // Raise / edit: "Other" asks what it is about; quick dates fill "Resolve by"
  document.querySelectorAll(".tk-form").forEach((form) => {
    const other = form.querySelector(".tk-other");
    const sync = () => { if (other) other.hidden = (form.querySelector("input[name=kind]:checked") || {}).value !== "other"; };
    form.addEventListener("change", (e) => { if (e.target.name === "kind") { sync(); if (!other.hidden) other.querySelector("input").focus(); } });
    sync();
    form.querySelectorAll("[data-due]").forEach((b) => b.addEventListener("click", () => {
      const due = form.querySelector("input[name=due_at]");
      due.value = b.dataset.due;
      due.dispatchEvent(new Event("change", { bubbles: true }));
    }));
  });
  // Filters panel: closes when tapping elsewhere
  document.addEventListener("click", (e) => {
    document.querySelectorAll(".tk-more-filters[open]").forEach((d) => { if (!d.contains(e.target)) d.open = false; });
  });

  // "Waiting for you" pop-up: close with the button, Esc, or a tap outside. It comes back in 4 hours.
  const closePopup = (pop) => { pop.classList.add("closing"); setTimeout(() => pop.remove(), 200); };
  const wirePopup = (pop) => {
    pop.querySelector("[data-tk-close]")?.addEventListener("click", () => closePopup(pop));
    pop.addEventListener("click", (e) => { if (e.target === pop) closePopup(pop); });
    pop.querySelector(".btn-primary")?.focus({ preventScroll: true });
  };
  document.addEventListener("keydown", (e) => {
    const pop = document.querySelector("[data-tk-popup]");
    if (e.key === "Escape" && pop) closePopup(pop);
  });
  document.querySelectorAll("[data-tk-popup]").forEach(wirePopup);

  // Live updates: while the app is open, ask every 20 s (every minute in the background) whether a ticket this person
  // is on changed. New ones: the bell rings, its count goes up, a message slides in at the top — and, if alerts are on
  // for this device, a phone / computer notification.
  const bell = document.querySelector("[data-bell]");
  if (!bell) return;
  const count = bell.querySelector("[data-bell-count]");
  let last = null, timer = null;
  let toasts = document.querySelector(".tk-toasts");
  const toast = (n) => {
    if (!toasts) { toasts = document.createElement("div"); toasts.className = "tk-toasts"; toasts.setAttribute("role", "status"); document.body.append(toasts); }
    const a = document.createElement("a");
    a.className = "tk-toast";
    a.href = n.url;
    a.innerHTML = '<span class="tk-ic">🔔</span><span><b></b><small>Tap to open</small></span>';
    a.querySelector("b").textContent = n.text;
    toasts.append(a);
    setTimeout(() => { a.classList.add("gone"); setTimeout(() => a.remove(), 300); }, 9000);
  };
  const sw = () => ("serviceWorker" in navigator && document.body.dataset.sw)
    ? navigator.serviceWorker.register(document.body.dataset.sw).then(() => navigator.serviceWorker.ready) : Promise.reject();
  const systemAlert = (n) => {
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    if (localStorage.getItem("bsrPush") === "1") return;  // pushed to this device already
    const opts = { body: "Tap to open", icon: document.body.dataset.icon, tag: `ticket-${n.id}`, data: { url: n.url } };
    sw().then((reg) => reg.showNotification(n.text, opts)).catch(() => {
      try { const x = new Notification(n.text, opts); x.onclick = () => { window.focus(); location.href = n.url; }; } catch (_) { /* phones without it */ }
    });
  };
  const showPopup = () => fetch(POPUP, { credentials: "same-origin" }).then((r) => r.json()).then((d) => {
    if (!d.html || document.querySelector("[data-tk-popup]")) return;
    const box = document.createElement("div");
    box.innerHTML = d.html.trim();
    const pop = box.firstElementChild;
    document.body.append(pop);
    wirePopup(pop);
  }).catch(() => {});
  const poll = () => {
    fetch(FEED + (last === null ? "" : `?after=${last}`), { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then((r) => (r.ok && (r.headers.get("content-type") || "").includes("json") ? r.json() : Promise.reject()))
      .then((d) => {
        if (count) { count.textContent = d.unread; count.hidden = !d.unread; }
        if (last !== null && d.new.length) {
          d.new.forEach((n) => { if (document.hidden) systemAlert(n); else toast(n); });
          bell.classList.remove("ring"); void bell.offsetWidth; bell.classList.add("ring");
        }
        last = d.last;
        if (d.popup && !document.hidden && !document.querySelector("[data-tk-popup]") && !/\/tickets\//.test(location.pathname)) showPopup();
      }).catch(() => {});
  };
  const schedule = () => { clearInterval(timer); timer = setInterval(poll, document.hidden ? 60000 : 20000); };
  document.addEventListener("visibilitychange", () => { if (!document.hidden) poll(); schedule(); });
  poll();
  schedule();

  // Alerts on this device (Web Push): once on, each update reaches this phone / computer even when the app is closed.
  const csrf = () => { try { return JSON.parse(document.body.getAttribute("hx-headers"))["X-CSRFToken"]; } catch (_) { return ""; } };
  const post = (url, body) => fetch(url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf() }, body: JSON.stringify(body) });
  const b64 = (s) => { const p = "=".repeat((4 - (s.length % 4)) % 4); const raw = atob((s + p).replace(/-/g, "+").replace(/_/g, "/")); return Uint8Array.from(raw, (c) => c.charCodeAt(0)); };
  const canPush = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const subscribe = () => sw().then((reg) => reg.pushManager.getSubscription().then((sub) => sub || fetch("/properties/tickets/push/key/", { credentials: "same-origin" })
    .then((r) => r.json()).then((d) => reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64(d.key) }))))
    .then((sub) => post("/properties/tickets/push/", sub.toJSON()).then(() => { localStorage.setItem("bsrPush", "1"); return sub; }));
  // Already on for this device: keep the server's copy fresh (browsers sometimes renew it).
  if (canPush && Notification.permission === "granted") subscribe().catch(() => {});
  const push = document.querySelector("[data-push]");
  if (push) {
    const state = push.querySelector("[data-push-state]"), on = push.querySelector("[data-push-on]");
    const test = push.querySelector("[data-push-test]"), off = push.querySelector("[data-push-off]");
    const ios = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    push.hidden = false;
    const show = () => {
      if (!canPush) {
        state.textContent = "This browser can’t show alerts.";
        push.querySelector("[data-push-ios]").hidden = !ios;
        return;
      }
      const p = Notification.permission;
      sw().then((reg) => reg.pushManager.getSubscription()).catch(() => null).then((sub) => {
        const live = p === "granted" && !!sub;
        on.hidden = live || p === "denied";
        test.hidden = off.hidden = !live;
        state.textContent = live ? "✓ Alerts are on for this device — even when the app is closed." : p === "denied"
          ? "Alerts are blocked for this site — allow notifications in the browser’s site settings, then reload." : "";
      });
    };
    show();
    on.addEventListener("click", () => Notification.requestPermission().then((p) => {
      if (p !== "granted") { show(); return; }
      state.textContent = "Turning on…";
      subscribe().then(show).catch(() => { state.textContent = "Couldn’t turn alerts on here — please try again."; });
    }));
    test.addEventListener("click", () => post("/properties/tickets/push/test/", {}).then(() => {
      state.textContent = "Test alert sent — it should appear in a few seconds.";
    }));
    off.addEventListener("click", () => sw().then((reg) => reg.pushManager.getSubscription()).then((sub) => {
      if (!sub) return show();
      return post("/properties/tickets/push/", { off: true, endpoint: sub.endpoint }).then(() => sub.unsubscribe())
        .then(() => { localStorage.removeItem("bsrPush"); show(); });
    }));
  }
})();

// Glass look on phones: the floating header stays on top — sections reached from Today's counters stop 20px below it.
// The search row slides away while scrolling down and comes back once the page is at the top again.
(() => {
  const bar = document.querySelector(".topbar");
  if (!bar) return;
  const root = document.documentElement;
  const search = bar.querySelector(".hdr-search");
  const can = () => search && root.classList.contains("ui-glass") && window.matchMedia("(max-width: 767px)").matches;
  let full = bar.offsetHeight, compactH = full;
  const measure = () => {
    if (root.classList.contains("hdr-compact")) return;
    full = bar.offsetHeight;
    compactH = search ? full - search.offsetHeight - 8 : full;
  };
  const setVar = () => root.style.setProperty("--hdr-h", `${can() && root.classList.contains("hdr-compact") ? compactH : full}px`);
  const compact = (on) => {
    if (on === root.classList.contains("hdr-compact")) return;
    root.classList.toggle("hdr-compact", on);
    setVar();
  };
  measure(); setVar();
  window.addEventListener("resize", () => { measure(); setVar(); });
  window.app = Object.assign(window.app || {}, { compactHeader: () => { if (can()) compact(true); } });
  if (!search) return;
  let ticking = false;
  const update = () => {
    ticking = false;
    if (!can()) { compact(false); return; }
    if (bar.contains(document.activeElement) && document.activeElement.matches("input")) { compact(false); return; }  // typing a search
    const y = window.scrollY;
    if (y > 60) compact(true);
    else if (y < 8) compact(false);
  };
  window.addEventListener("scroll", () => { if (!ticking) { ticking = true; requestAnimationFrame(update); } }, { passive: true });
  window.addEventListener("scrollend", update);  // the page came to rest (e.g. back at the top)
  update();
})();

// Phones and tablets (no mouse): putting the focus on a field opens the device's own picker or keyboard there
const touchOnly = () => window.matchMedia("(hover: none) and (pointer: coarse)").matches;

// The field a tap is for: itself, or the one its label belongs to (a tap on a label puts the focus on its field)
const fieldAt = (el) => {
  const label = el.closest && !el.closest("input, select, button, a") && el.closest("label");
  return label ? label.control : el.closest ? el.closest("select") || el : el;
};

// Date / time fields: tapping anywhere in the field opens the calendar, not only the small icon
document.addEventListener("click", (e) => {
  const el = e.target;
  if (!(el instanceof HTMLInputElement) || !/^(date|time|datetime-local|month|week)$/.test(el.type) || el.readOnly || el.disabled) return;
  if (el.type === "date" && document.documentElement.classList.contains("ui-glass")) return;  // glass: our own calendar
  if (touchOnly()) return;  // phones and tablets open theirs on the tap itself: asking again would open it twice
  try { el.showPicker(); } catch (_) { /* older browsers: the icon still opens it */ }
});

// Glass look: dropdowns open a glass list right under the field (on phones a sheet from the bottom) instead of the
// browser's own list, which can't be styled and may open away from the field. The real <select> stays in the form:
// picking sets it and fires "change", so every page's behaviour (submit on change, totals…) is unchanged.
(() => {
  if (!document.documentElement.classList.contains("ui-glass")) return;
  const phone = () => window.matchMedia("(max-width: 767px)").matches;
  const usable = (s) => s instanceof HTMLSelectElement && !s.multiple && s.size <= 1 && !s.disabled && !s.closest("[data-native]");
  let pop = null, owner = null;

  function close(refocus) {
    if (!pop) return;
    pop.remove();
    document.removeEventListener("keydown", onKey, true);
    // back to the field for the keyboard — not on touch, where iOS would open its own picker on top
    if (refocus && owner && !touchOnly()) owner.focus({ preventScroll: true });
    pop = owner = null;
  }
  function choose(opt) {
    const s = owner;
    close(true);
    if (s.value !== opt.value) {
      s.value = opt.value;
      s.dispatchEvent(new Event("input", { bubbles: true }));
      s.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
  function onKey(e) {
    const items = [...pop.querySelectorAll(".gsel-opt:not(:disabled)")];
    const i = items.indexOf(document.activeElement);
    if (e.key === "Escape") { e.preventDefault(); close(true); }
    else if (e.key === "ArrowDown") { e.preventDefault(); (items[i + 1] || items[0]).focus(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); (items[i - 1] || items[items.length - 1]).focus(); }
    else if (e.key === "Tab") close(false);
    else if (e.key.length === 1 && /\S/.test(e.key)) {  // type a letter: jump to the next option starting with it
      const k = e.key.toLowerCase();
      const next = items.slice(i + 1).concat(items.slice(0, i + 1)).find((b) => b.textContent.trim().toLowerCase().startsWith(k));
      if (next) next.focus();
    }
  }
  function open(s) {
    close(false);
    owner = s;
    pop = document.createElement("div");
    pop.className = "gsel-pop" + (phone() ? " is-sheet" : "");
    pop.setAttribute("role", "listbox");
    const name = s.getAttribute("aria-label") || (s.labels && s.labels[0] ? s.labels[0].textContent.replace("*", "").trim() : "");
    if (name) pop.setAttribute("aria-label", name);
    if (phone() && name) {
      const h = document.createElement("div");
      h.className = "gsel-title";
      h.textContent = name;
      pop.append(h);
    }
    const list = document.createElement("div");
    list.className = "gsel-list";
    let current = null;
    [...s.children].forEach((node) => {
      const opts = node.tagName === "OPTGROUP" ? [...node.children] : [node];
      if (node.tagName === "OPTGROUP") {
        const g = document.createElement("div");
        g.className = "gsel-group";
        g.textContent = node.label;
        list.append(g);
      }
      opts.forEach((o) => {
        if (o.hidden) return;
        const b = document.createElement("button");
        b.type = "button";
        b.className = "gsel-opt";
        b.setAttribute("role", "option");
        b.textContent = o.textContent;
        b.disabled = o.disabled || node.disabled;
        if (o.selected) { b.classList.add("on"); b.setAttribute("aria-selected", "true"); current = b; }
        b.addEventListener("click", () => choose(o));
        list.append(b);
      });
    });
    pop.append(list);
    document.body.append(pop);
    if (!phone()) {
      const r = s.getBoundingClientRect();
      const width = Math.max(r.width, 180);
      pop.style.width = `${width}px`;
      pop.style.left = `${Math.min(r.left, window.innerWidth - width - 8)}px`;
      const below = window.innerHeight - r.bottom - 12, above = r.top - 12;
      const h = Math.min(list.scrollHeight + 12, Math.max(below, above), 360);
      pop.style.maxHeight = `${h}px`;
      if (below >= Math.min(h, 200) || below >= above) pop.style.top = `${r.bottom + 6}px`;
      else pop.style.top = `${r.top - 6 - h}px`;
    }
    (current || list.querySelector(".gsel-opt:not(:disabled)"))?.focus({ preventScroll: true });
    if (current) current.scrollIntoView({ block: "nearest" });
    document.addEventListener("keydown", onKey, true);
  }

  // Open ours instead of the browser's list: mouse, touch, and the keys that would open it
  document.addEventListener("mousedown", (e) => {
    const s = e.target.closest && e.target.closest("select");
    if (!usable(s) || e.button !== 0) return;
    e.preventDefault();
    if (owner === s) close(true); else open(s);
  });
  let touchY = null;
  document.addEventListener("touchstart", (e) => { touchY = e.touches[0].clientY; }, { passive: true });
  document.addEventListener("touchend", (e) => {
    const s = fieldAt(e.target);
    if (!usable(s)) return;
    if (touchY !== null && Math.abs(e.changedTouches[0].clientY - touchY) > 10) return;  // it was a scroll
    e.preventDefault();
    if (document.activeElement) document.activeElement.blur();  // a keyboard left open goes away
    if (owner === s) { close(true); return; }
    open(s);
  }, { passive: false });
  document.addEventListener("keydown", (e) => {
    const s = e.target;
    if (!usable(s) || pop) return;
    if (e.key === " " || e.key === "Enter" || e.key === "F4" || (e.altKey && /Arrow(Down|Up)/.test(e.key))) { e.preventDefault(); open(s); }
  });
  // Close when tapping elsewhere, scrolling the page or resizing
  document.addEventListener("pointerdown", (e) => { if (pop && !pop.contains(e.target) && e.target !== owner) close(false); }, true);
  window.addEventListener("scroll", (e) => { if (pop && !pop.contains(e.target)) close(false); }, true);
  let lastW = window.innerWidth;  // phones "resize" when the address bar hides: only a real width change closes it
  window.addEventListener("resize", () => { if (window.innerWidth !== lastW) { lastW = window.innerWidth; close(false); } });
})();

// Glass look: a glass calendar for date fields — under the field and as wide as it (a sheet from the bottom on phones).
// Typing the date still works; picking a day sets the field and fires "change" like the browser's own calendar.
(() => {
  if (!document.documentElement.classList.contains("ui-glass")) return;
  const phone = () => window.matchMedia("(max-width: 767px)").matches;
  const pad = (n) => String(n).padStart(2, "0");
  const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const parse = (v) => { const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(v || ""); return m ? new Date(+m[1], m[2] - 1, +m[3]) : null; };
  const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  let pop = null, owner = null, shown = null;

  function close(refocus) {
    if (!pop) return;
    pop.remove();
    document.removeEventListener("keydown", onKey, true);
    // back to the field for the keyboard — not on touch, where iOS would open its own picker on top
    if (refocus && owner && !touchOnly()) owner.focus({ preventScroll: true });
    pop = owner = null;
  }
  function pick(v) {
    const inp = owner;
    close(true);
    if (inp.value !== v) {
      inp.value = v;
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      inp.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }
  function onKey(e) {
    if (e.key === "Escape") { e.preventDefault(); close(true); return; }
    const days = [...pop.querySelectorAll(".gcal-day:not(:disabled)")];
    const i = days.indexOf(document.activeElement);
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -7, ArrowDown: 7 }[e.key];
    if (step && i >= 0) {
      e.preventDefault();
      const d = parse(days[i].dataset.v); d.setDate(d.getDate() + step);
      const target = pop.querySelector(`.gcal-day[data-v="${iso(d)}"]:not(:disabled)`);
      if (target) target.focus(); else { shown = new Date(d.getFullYear(), d.getMonth(), 1); render(iso(d)); }
    }
  }
  function render(focusV) {
    const value = owner.value, today = iso(new Date());
    const min = owner.min || "", max = owner.max || "";
    const first = new Date(shown.getFullYear(), shown.getMonth(), 1);
    const start = new Date(first); start.setDate(1 - ((first.getDay() + 6) % 7));  // weeks start on Monday
    let html = `<div class="gcal-head"><button type="button" class="gcal-nav" data-m="-1" aria-label="Previous month">‹</button>` +
      `<b>${MONTHS[shown.getMonth()]} ${shown.getFullYear()}</b>` +
      `<button type="button" class="gcal-nav" data-m="1" aria-label="Next month">›</button></div><div class="gcal-grid">` +
      ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"].map((w) => `<span class="gcal-wd">${w}</span>`).join("");
    for (let k = 0; k < 42; k++) {
      const d = new Date(start); d.setDate(start.getDate() + k);
      const v = iso(d), off = (min && v < min) || (max && v > max);
      const cls = ["gcal-day", d.getMonth() !== shown.getMonth() && "out", v === today && "today", v === value && "on"].filter(Boolean).join(" ");
      html += `<button type="button" class="${cls}" data-v="${v}"${off ? " disabled" : ""} aria-label="${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}"${v === value ? ' aria-pressed="true"' : ""}>${d.getDate()}</button>`;
    }
    html += `</div><div class="gcal-foot">${owner.required ? "<span></span>" : '<button type="button" data-clear>Clear</button>'}<button type="button" data-today>Today</button></div>`;
    pop.innerHTML = html;
    const f = pop.querySelector(`.gcal-day[data-v="${focusV || value || today}"]:not(:disabled)`) || pop.querySelector(".gcal-day:not(:disabled)");
    if (f) f.focus({ preventScroll: true });
  }
  function place() {
    if (phone()) { pop.classList.add("is-sheet"); return; }
    const r = owner.getBoundingClientRect();
    const width = Math.max(r.width, 300);
    pop.style.width = `${width}px`;
    pop.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - width - 8))}px`;
    const h = pop.offsetHeight;
    pop.style.top = `${window.innerHeight - r.bottom - 12 >= h || r.top < h ? r.bottom + 6 : r.top - 6 - h}px`;
  }
  function open(inp) {
    close(false);
    owner = inp;
    const v = parse(inp.value) || parse(inp.min) || new Date();
    shown = new Date(v.getFullYear(), v.getMonth(), 1);
    pop = document.createElement("div");
    pop.className = "gcal";
    pop.setAttribute("role", "dialog");
    const name = inp.labels && inp.labels[0] ? inp.labels[0].textContent.replace("*", "").trim() : inp.getAttribute("aria-label") || "Pick a date";
    pop.setAttribute("aria-label", name);
    pop.addEventListener("click", (e) => {
      const b = e.target.closest("button");
      if (!b) return;
      if (b.dataset.m) { shown = new Date(shown.getFullYear(), shown.getMonth() + +b.dataset.m, 1); render(); }
      else if (b.dataset.v) pick(b.dataset.v);
      else if (b.hasAttribute("data-today")) pick(iso(new Date()));
      else if (b.hasAttribute("data-clear")) pick("");
    });
    document.body.append(pop);
    render();
    place();
    document.addEventListener("keydown", onKey, true);
  }

  document.addEventListener("click", (e) => {
    const el = e.target;
    if (!(el instanceof HTMLInputElement) || el.type !== "date" || el.readOnly || el.disabled) return;
    if (owner === el) return;
    open(el);
  });
  // phones: only our calendar (not the phone's own date wheel as well)
  let touchY = null;
  document.addEventListener("touchstart", (e) => { touchY = e.touches[0].clientY; }, { passive: true });
  document.addEventListener("touchend", (e) => {
    const el = fieldAt(e.target);
    if (!(el instanceof HTMLInputElement) || el.type !== "date" || el.readOnly || el.disabled) return;
    if (touchY !== null && Math.abs(e.changedTouches[0].clientY - touchY) > 10) return;  // it was a scroll
    e.preventDefault();
    if (document.activeElement) document.activeElement.blur();  // a keyboard left open goes away
    if (owner !== el) open(el);
  }, { passive: false });
  document.addEventListener("keydown", (e) => {
    const el = e.target;
    if (el instanceof HTMLInputElement && el.type === "date" && !pop && (e.key === "F4" || (e.altKey && e.key === "ArrowDown"))) { e.preventDefault(); open(el); }
  });
  document.addEventListener("pointerdown", (e) => { if (pop && !pop.contains(e.target) && e.target !== owner) close(false); }, true);
  window.addEventListener("scroll", (e) => { if (pop && !pop.contains(e.target)) close(false); }, true);
  let lastW = window.innerWidth;
  window.addEventListener("resize", () => { if (window.innerWidth !== lastW) { lastW = window.innerWidth; close(false); } });
})();

// Today's counters glide to their section without adding "#vacant" etc. to the address — so opening or refreshing
// the site later starts at the top, not at the section last tapped. An old address with such a "#…" also opens at the top.
(() => {
  const stats = document.querySelector(".stats");
  if (!stats) return;
  const ids = [...stats.querySelectorAll('a.stat[href^="#"]')].map((a) => a.getAttribute("href").slice(1));
  if (location.hash && ids.includes(location.hash.slice(1))) {
    history.replaceState(null, "", location.pathname + location.search);
    window.scrollTo(0, 0);
    requestAnimationFrame(() => window.scrollTo(0, 0));
  }
  stats.addEventListener("click", (e) => {
    const a = e.target.closest('a.stat[href^="#"]');
    const target = a && document.getElementById(a.getAttribute("href").slice(1));
    if (!target) return;
    e.preventDefault();
    // phones, glass: the search row slides away as the page moves down — stop 20px below the smaller header
    if (window.app && window.app.compactHeader) window.app.compactHeader();
    target.scrollIntoView({ behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
  });
})();

// Housekeeping: "Cleaned" / "Undo" / "Mark to clean" save without reloading the page; the button turns into the other
// one, and the room's 🧹 in "Vacant tonight" goes or comes back.
document.addEventListener("submit", (e) => {
  const form = e.target;
  if (!form.matches || !form.matches("form[data-clean-toggle]")) return;
  e.preventDefault();
  const data = new FormData(form);
  form.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  fetch(form.action, { method: "POST", body: data, headers: { "X-Requested-With": "fetch" } })
    .then((r) => r.json())
    .then((d) => {
      if (!d.ok) throw new Error();
      const token = form.querySelector('[name="csrfmiddlewaretoken"]').outerHTML;
      const next = form.querySelector('[name="next"]').outerHTML;
      const n = form.dataset.number;
      form.innerHTML = token + next + (d.clean
        ? `<input type="hidden" name="dirty" value="1"><span class="chip chip-clean">✓ ${n} clean</span> <button class="link-btn small" title="Put room ${n} back on the list to clean">Undo</button>`
        : `<button class="chip chip-dirty" title="Tap when room ${n} is clean">🧹 ${n} — Cleaned</button>`);
      const chip = document.querySelector(`[data-room-chip="${form.dataset.room}"]`);
      if (chip) {
        chip.classList.toggle("chip-dirty", !d.clean);
        const mark = chip.querySelector(".dirty-mark");
        if (d.clean && mark) mark.remove();
        if (!d.clean && !mark) chip.insertAdjacentHTML("beforeend", '<span class="dirty-mark"> · 🧹</span>');
      }
    })
    .catch(() => form.submit());  // couldn't save in the background: send it the usual way
});

// Housekeeping: tell a staying guest on WhatsApp that their room was cleaned — or why it wasn't. The owner checks the
// message (and the reason) first; Send opens the chat in the same tap (so iPhones allow it) and marks it sent.
(() => {
  const sheet = document.querySelector("[data-hk-sheet]");
  const cfg = document.querySelector("[data-hk]");
  const msgEl = document.getElementById("hk-msg");
  if (!sheet || !cfg || !msgEl) return;
  const msg = JSON.parse(msgEl.textContent);
  const text = sheet.querySelector("[data-hk-text]");
  const whyBox = sheet.querySelector("[data-hk-why]");
  let row = null;
  const fill = (s, v) => s.replace(/\{(\w+)\}/g, (m, k) => (k in v ? v[k] : m));
  const compose = () => {
    const d = row.dataset;
    const why = (sheet.querySelector("input[name=hk-why]:checked") || {}).value || d.reason;
    text.value = fill(d.kind === "cleaned" ? msg.cleaned : msg.not,
      { guest: d.guest, room: d.room, time: d.time, reason: msg.reasons[why] || msg.reasons.later });
  };
  document.querySelectorAll("[data-hk-tell]").forEach((btn) => btn.addEventListener("click", () => {
    row = btn;
    sheet.querySelector("[data-hk-room]").textContent = btn.dataset.room;
    sheet.querySelector("[data-hk-guest]").textContent = btn.dataset.guest + (btn.dataset.till ? " · staying till " + btn.dataset.till : "");
    whyBox.hidden = btn.dataset.kind === "cleaned";
    const pick = sheet.querySelector(`input[name=hk-why][value="${btn.dataset.reason}"]`) || sheet.querySelector("input[name=hk-why][value=later]");
    if (pick) pick.checked = true;
    compose();
    sheet.showModal();
  }));
  sheet.querySelectorAll("input[name=hk-why]").forEach((r) => r.addEventListener("change", compose));
  sheet.querySelector("[data-hk-send]").addEventListener("click", () => {
    if (!row) return;
    const q = "phone=" + row.dataset.phone + "&text=" + encodeURIComponent(text.value);
    const mobile = cfg.dataset.mobile === "1";
    const token = document.body.getAttribute("hx-headers");
    let csrf = "";
    try { csrf = JSON.parse(token)["X-CSRFToken"]; } catch (e) { /* no token: the mark just won't save */ }
    fetch(cfg.dataset.told.replace("/0/", "/" + row.dataset.id + "/"), {
      method: "POST", keepalive: true, credentials: "same-origin",
      headers: { "X-CSRFToken": csrf, "X-Requested-With": "fetch" },
    }).then((r) => { if (r.ok) { const s = document.querySelector(`[data-hk-sent="${row.dataset.id}"]`); if (s) s.hidden = false; } })
      .catch(() => {});
    if (mobile) location.href = "whatsapp://send?" + q;
    else window.open("https://web.whatsapp.com/send?" + q, "whatsapp");
    sheet.close();
  });
})();

// Picked files: a preview under the picker before anything is sent — photos as thumbnails, PDFs and videos as tiles.
// Tap one to see it large (the file viewer) and check it's the right file; × takes a wrong one out again.
// Pickers marked data-confirm-upload get an Upload button instead of sending as soon as files are picked.
(() => {
  const kindOf = (f) => (f.type.startsWith("image/") ? "image" : f.type === "application/pdf" ? "pdf"
    : f.type.startsWith("video/") ? "video" : "file");
  const ICON = { pdf: "📄", video: "🎬", file: "📎" };
  let groups = 0;
  const tile = (f, group) => {
    const k = kindOf(f), a = document.createElement("a");
    a.className = "pick-thumb k-" + k;
    a.href = URL.createObjectURL(f);
    a.dataset.viewer = group;
    a.dataset.kind = k;
    a.title = f.name;
    if (k === "image") { const img = document.createElement("img"); img.alt = ""; img.src = a.href; a.append(img); }
    else { const s = document.createElement("span"); s.textContent = ICON[k]; a.append(s); }
    return a;
  };
  window.appPickTile = tile;  // the ID file list uses it too
  const render = (input) => {
    let box = input._pickBox;
    if (!box) {
      box = document.createElement("div");
      box.className = "pick-preview";
      (input.closest("label") || input).after(box);
      input._pickBox = box;
      input._pickGroup = "pick-" + (++groups);
    }
    box.querySelectorAll("a[href^='blob:']").forEach((a) => URL.revokeObjectURL(a.href));
    box.innerHTML = "";
    const files = Array.from(input.files || []);
    box.hidden = !files.length;
    if (!files.length) return;
    files.forEach((f, i) => {
      const cell = document.createElement("div");
      cell.className = "pick-cell";
      cell.append(tile(f, input._pickGroup));
      const name = document.createElement("small");
      name.textContent = f.name;
      const drop = document.createElement("button");
      drop.type = "button";
      drop.className = "pick-drop";
      drop.setAttribute("aria-label", "Take out " + f.name);
      drop.textContent = "×";
      drop.addEventListener("click", () => {
        if (typeof DataTransfer === "undefined") { input.value = ""; render(input); return; }
        const dt = new DataTransfer();
        files.forEach((g, j) => { if (j !== i) dt.items.add(g); });
        input.files = dt.files;
        render(input);
      });
      cell.append(name, drop);
      box.append(cell);
    });
    const hint = document.createElement("p");
    hint.className = "pick-hint";
    hint.textContent = files.length > 1 ? "Tap a file to check it before saving." : "Tap to check it before saving.";
    box.append(hint);
    if (input.hasAttribute("data-confirm-upload")) {
      const bar = document.createElement("div");
      bar.className = "pick-bar";
      bar.innerHTML = '<button class="btn btn-primary btn-sm"></button><button type="button" class="btn btn-ghost btn-sm">Cancel</button>';
      bar.firstChild.textContent = `Upload ${files.length} file${files.length > 1 ? "s" : ""}`;
      bar.lastChild.addEventListener("click", () => { input.value = ""; render(input); });
      box.append(bar);
    }
  };
  document.addEventListener("change", (e) => {
    const input = e.target;
    if (!input.matches || !input.matches('input[type="file"]') || input.matches("[data-stage-input]")) return;
    render(input);
  });
})();


// Two-box pickers, like Django admin's: <select multiple data-dual> becomes "Available" (with a filter) → "Chosen".
// The original select stays in the form (hidden) and keeps which options are picked; without JavaScript it's a plain
// multiple-choice list.
(function () {
  const build = (select) => {
    const box = document.createElement("div");
    box.className = "dual";
    box.innerHTML =
      '<div class="dual-col"><div class="dual-head">Available</div><input type="search" class="dual-filter" placeholder="Filter" aria-label="Filter">' +
      '<select multiple class="dual-from"></select><button type="button" class="btn btn-ghost btn-sm dual-all">Choose all ⇉</button></div>' +
      '<div class="dual-mid"><button type="button" class="btn btn-outline btn-sm dual-add" title="Choose">→</button>' +
      '<button type="button" class="btn btn-outline btn-sm dual-remove" title="Remove">←</button></div>' +
      '<div class="dual-col"><div class="dual-head">Chosen <span class="dual-count"></span></div>' +
      '<input class="dual-spacer" tabindex="-1" aria-hidden="true" disabled><select multiple class="dual-to"></select><button type="button" class="btn btn-ghost btn-sm dual-none">⇇ Remove all</button></div>';
    const [from, to] = box.querySelectorAll("select");
    const filter = box.querySelector(".dual-filter");
    const size = Math.max(6, Math.min(14, Number(select.getAttribute("size")) || 10));
    from.size = to.size = size;
    from.setAttribute("aria-label", "Available — " + (select.getAttribute("aria-label") || ""));
    to.setAttribute("aria-label", "Chosen — " + (select.getAttribute("aria-label") || ""));
    const opts = () => Array.from(select.options);
    const render = () => {
      const q = filter.value.trim().toLowerCase();
      [from, to].forEach((list) => list.replaceChildren());
      const groups = new Map();
      opts().forEach((o) => {
        const target = o.selected ? to : from;
        if (!o.selected && q && !o.text.toLowerCase().includes(q)) return;
        let parent = target;
        const g = o.parentElement.tagName === "OPTGROUP" ? o.parentElement.label : "";
        if (g) {
          const k = (o.selected ? "to:" : "from:") + g;
          if (!groups.has(k)) {
            const og = document.createElement("optgroup");
            og.label = g;
            target.append(og);
            groups.set(k, og);
          }
          parent = groups.get(k);
        }
        const copy = new Option(o.text, o.value);
        copy.title = o.title || o.text;
        parent.append(copy);
      });
      box.querySelector(".dual-count").textContent = "(" + opts().filter((o) => o.selected).length + ")";
    };
    const move = (list, on) => {
      const values = new Set(Array.from(list.selectedOptions).map((o) => o.value));
      opts().forEach((o) => { if (values.has(o.value)) o.selected = on; });
      render();
    };
    box.querySelector(".dual-add").addEventListener("click", () => move(from, true));
    box.querySelector(".dual-remove").addEventListener("click", () => move(to, false));
    from.addEventListener("dblclick", () => move(from, true));
    to.addEventListener("dblclick", () => move(to, false));
    box.querySelector(".dual-all").addEventListener("click", () => {
      Array.from(from.options).forEach((o) => { o.selected = true; });
      move(from, true);
    });
    box.querySelector(".dual-none").addEventListener("click", () => {
      opts().forEach((o) => { o.selected = false; });
      render();
    });
    filter.addEventListener("input", render);
    filter.addEventListener("keydown", (e) => { if (e.key === "Enter") e.preventDefault(); });
    select.hidden = true;
    select.after(box);
    render();
  };
  document.querySelectorAll("select[multiple][data-dual]").forEach(build);
})();
