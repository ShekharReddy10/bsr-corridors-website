/* Caretaker pages: change the time, see the photos taken, record a voice note, and send a problem with all of it. */
(function () {
  "use strict";

  // A photo just taken, full screen: tap anywhere to close; "Remove" when the page allows taking it out.
  function showBig(src, onRemove) {
    var box = document.createElement("div");
    box.className = "c-zoom";
    var img = document.createElement("img");
    img.src = src;
    img.alt = "";
    box.appendChild(img);
    if (onRemove) {
      var rm = document.createElement("button");
      rm.type = "button";
      rm.className = "c-zoom-remove";
      rm.textContent = document.documentElement.lang === "hi" ? "हटाएँ" : "Remove";
      rm.addEventListener("click", function (e) { e.stopPropagation(); onRemove(); box.remove(); });
      box.appendChild(rm);
    }
    box.addEventListener("click", function () { box.remove(); });
    document.body.appendChild(box);
  }

  // ── One room: "Change" the time; the photo's name once taken ──
  var roomForm = document.querySelector("[data-care-room]");
  if (roomForm) {
    var change = roomForm.querySelector("[data-time-change]");
    var input = roomForm.querySelector("[data-time]");
    var shown = roomForm.querySelector("[data-time-text]");
    if (change && input) {
      change.addEventListener("click", function () {
        input.hidden = false;
        shown.hidden = true;
        change.hidden = true;
        input.focus();
        if (input.showPicker) { try { input.showPicker(); } catch (e) { /* not allowed here */ } }
      });
    }
    var photo = roomForm.querySelector("[data-photo]");
    var photoName = roomForm.querySelector("[data-photo-name]");
    var photoBox = roomForm.querySelector("[data-photo-preview]");
    if (photo && photoName) {
      photo.addEventListener("change", function () {
        photoName.textContent = photo.files.length ? "✓ " + photo.files[0].name : "";
        if (!photoBox) { return; }
        photoBox.innerHTML = "";
        photoBox.hidden = !photo.files.length;
        if (!photo.files.length) { return; }
        // the photo just taken: tap to see it large; "Take again" if it's blurred or the wrong room
        var img = document.createElement("img");
        img.className = "c-thumb";
        img.alt = "";
        img.src = URL.createObjectURL(photo.files[0]);
        img.addEventListener("click", function () { showBig(img.src); });
        var again = document.createElement("button");
        again.type = "button";
        again.className = "c-again";
        again.textContent = photoBox.dataset.again || "Take again";
        again.addEventListener("click", function () { photo.value = ""; photo.dispatchEvent(new Event("change")); photo.click(); });
        photoBox.appendChild(img);
        photoBox.appendChild(again);
      });
    }
    roomForm.addEventListener("submit", function () {
      var btn = roomForm.querySelector(".c-save");
      if (btn) { setTimeout(function () { btn.disabled = true; }, 0); }
    });
  }

  // ── A problem: room, what, photos, voice note → the owner ──
  var form = document.querySelector("[data-care-problem]");
  if (!form) { return; }
  var shots = form.querySelector("[data-shots]");
  var shotsInput = form.querySelector("[data-shots-input]");
  var photos = [];
  var errorBox = form.querySelector("[data-error]");

  function addThumb(file) {
    var img = document.createElement("img");
    img.className = "c-thumb";
    img.alt = "";
    img.src = URL.createObjectURL(file);
    img.addEventListener("click", function () {  // see it large; a wrong one can be taken out there
      showBig(img.src, function () {
        var i = Array.prototype.indexOf.call(shots.querySelectorAll(".c-thumb"), img);
        if (i >= 0) { photos.splice(i, 1); }
        img.remove();
      });
    });
    shots.appendChild(img);
  }
  if (shotsInput) {
    shotsInput.addEventListener("change", function () {
      Array.prototype.forEach.call(shotsInput.files, function (f) { photos.push(f); addThumb(f); });
      shotsInput.value = "";  // the next tap adds more photos (kept above)
    });
  }

  // Voice note: tap to start, tap to stop.
  var voiceBox = form.querySelector("[data-voice]");
  var voiceBlob = null, recorder = null, chunks = [], timer = null;
  var micBtn = form.querySelector("[data-voice-btn]");
  var state = form.querySelector("[data-voice-state]");
  var play = form.querySelector("[data-voice-play]");
  var del = form.querySelector("[data-voice-del]");
  if (voiceBox && window.MediaRecorder && navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
    voiceBox.hidden = false;
    micBtn.addEventListener("click", function () {
      if (recorder && recorder.state === "recording") { recorder.stop(); return; }
      navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
        chunks = [];
        recorder = new MediaRecorder(stream);
        recorder.ondataavailable = function (e) { if (e.data && e.data.size) { chunks.push(e.data); } };
        recorder.onstop = function () {
          stream.getTracks().forEach(function (tr) { tr.stop(); });
          clearInterval(timer);
          micBtn.classList.remove("rec");
          voiceBlob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
          play.src = URL.createObjectURL(voiceBlob);
          play.hidden = false;
          del.hidden = false;
          state.textContent = state.dataset.done;
        };
        recorder.start();
        micBtn.classList.add("rec");
        var secs = 0;
        state.textContent = state.dataset.rec + " 0:00";
        timer = setInterval(function () {
          secs += 1;
          state.textContent = state.dataset.rec + " " + Math.floor(secs / 60) + ":" + String(secs % 60).padStart(2, "0");
          if (secs >= 180) { recorder.stop(); }  // 3 minutes is plenty
        }, 1000);
      }).catch(function () { state.textContent = form.dataset.voiceNo; });
    });
    del.addEventListener("click", function () {
      voiceBlob = null;
      play.hidden = true;
      play.removeAttribute("src");
      del.hidden = true;
      state.textContent = state.dataset.idle;
    });
  }

  function fail(msg) {
    errorBox.textContent = msg;
    errorBox.hidden = false;
    errorBox.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    if (!form.querySelector("input[name=room]:checked")) { fail(form.dataset.needRoom); return; }
    if (!form.querySelector("input[name=what]:checked")) { fail(form.dataset.needWhat); return; }
    errorBox.hidden = true;
    var data = new FormData(form);
    data.delete("photos");
    photos.forEach(function (f) { data.append("photos", f, f.name); });
    if (voiceBlob) {
      var ext = (voiceBlob.type.indexOf("mp4") > -1) ? "m4a" : "webm";
      data.append("voice", voiceBlob, "voice-note." + ext);
    }
    var btn = form.querySelector("[data-send]");
    btn.disabled = true;
    fetch(form.action || location.href, { method: "POST", body: data, headers: { "X-Requested-With": "fetch" }, credentials: "same-origin" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (d.ok) { location.href = d.next; } else { btn.disabled = false; fail(d.error || "?"); }
      })
      .catch(function () { btn.disabled = false; form.submit(); });
  });
})();
