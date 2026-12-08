/* Self check-in: is this photo an ID? Runs on the guest's own phone, free — the photo is never sent anywhere else.
   1. The Aadhaar QR code (back of the card / e-Aadhaar): read here, its UIDAI signature checked on the server
      (core/idcheck.py) — then name, date of birth and address are UIDAI's own.
   2. Otherwise the text is read (Tesseract): it must look like an ID — ID words, a valid Aadhaar number, a
      passport's machine-readable lines, a licence or voter ID number — and the date of birth is looked for.
   window.IdCheck.check(file) → { qr } | { ocr: { is_id, dob, kind } } | { pdf: true } | { failed: true } */
(function () {
  const ZXING = "https://cdn.jsdelivr.net/npm/@zxing/library@0.21.3/umd/index.min.js";
  const TESSERACT = "https://cdn.jsdelivr.net/npm/tesseract.js@5.1.1/dist/tesseract.min.js";
  const MAX_SIDE = 2000;

  const loaded = {};
  function load(src) {
    loaded[src] = loaded[src] || new Promise((ok, bad) => {
      const s = document.createElement("script");
      s.src = src; s.async = true; s.crossOrigin = "anonymous";
      s.onload = ok; s.onerror = () => { delete loaded[src]; bad(new Error("couldn't load " + src)); };
      document.head.append(s);
    });
    return loaded[src];
  }

  async function canvasOf(file, turn = 0) {
    const img = await createImageBitmap(file);
    const k = Math.min(1, MAX_SIDE / Math.max(img.width, img.height));
    const w = Math.round(img.width * k), h = Math.round(img.height * k);
    const c = document.createElement("canvas");
    const side = turn % 180 !== 0;
    c.width = side ? h : w; c.height = side ? w : h;
    const g = c.getContext("2d");
    g.translate(c.width / 2, c.height / 2); g.rotate((turn * Math.PI) / 180);
    g.drawImage(img, -w / 2, -h / 2, w, h);
    return c;
  }

  // ── 1. QR code ──
  async function readQr(canvas) {
    if ("BarcodeDetector" in window) {  // Android Chrome: built in, fast
      try {
        const found = await new window.BarcodeDetector({ formats: ["qr_code"] }).detect(canvas);
        const hit = found.find((f) => looksAadhaarQr(f.rawValue));
        if (hit) return hit.rawValue;
      } catch (_) { /* fall through to ZXing */ }
    }
    try {
      await load(ZXING);
      const Z = window.ZXing;
      const reader = new Z.MultiFormatReader();
      reader.setHints(new Map([[Z.DecodeHintType.TRY_HARDER, true], [Z.DecodeHintType.POSSIBLE_FORMATS, [Z.BarcodeFormat.QR_CODE]]]));
      const bmp = new Z.BinaryBitmap(new Z.HybridBinarizer(new Z.HTMLCanvasElementLuminanceSource(canvas)));
      const text = reader.decode(bmp).getText();
      return looksAadhaarQr(text) ? text : "";
    } catch (_) { return ""; }
  }
  const looksAadhaarQr = (t) => !!t && (/^\d{300,}$/.test(t.trim()) || t.includes("<PrintLetterBarcodeData"));

  // ── 2. Text ──
  let worker = null;
  async function readText(canvas) {
    await load(TESSERACT);
    worker = worker || await window.Tesseract.createWorker("eng");
    const { data } = await worker.recognize(canvas);
    return data.text || "";
  }

  // Verhoeff check digit — every real Aadhaar number passes it
  const D = [[0,1,2,3,4,5,6,7,8,9],[1,2,3,4,0,6,7,8,9,5],[2,3,4,0,1,7,8,9,5,6],[3,4,0,1,2,8,9,5,6,7],[4,0,1,2,3,9,5,6,7,8],
             [5,9,8,7,6,0,4,3,2,1],[6,5,9,8,7,1,0,4,3,2],[7,6,5,9,8,2,1,0,4,3],[8,7,6,5,9,3,2,1,0,4],[9,8,7,6,5,4,3,2,1,0]];
  const P = [[0,1,2,3,4,5,6,7,8,9],[1,5,7,6,2,8,3,0,9,4],[5,8,0,3,7,9,6,1,4,2],[8,9,1,6,0,4,3,5,2,7],[9,4,5,3,1,2,6,8,7,0],
             [4,2,8,6,5,7,3,9,0,1],[2,7,9,3,8,0,6,4,1,5],[7,0,4,6,9,1,3,2,5,8]];
  function verhoeff(num) {
    let c = 0;
    [...num].reverse().forEach((ch, i) => { c = D[c][P[i % 8][+ch]]; });
    return c === 0;
  }

  const WORDS = ["government of india", "govt of india", "govt. of india", "aadhaar", "aadhar", "unique identification",
    "republic of india", "passport", "driving licence", "driving license", "union of india", "transport", "election commission",
    "elector", "identity card", "income tax", "permanent account", "date of birth", "dob", "year of birth", "male", "female",
    "address", "valid till", "s/o", "d/o", "w/o", "father"];

  function plausible(y, m, d) {
    const dt = new Date(Date.UTC(y, m - 1, d));
    if (dt.getUTCMonth() !== m - 1) return null;
    const age = (Date.now() - dt) / 31557600000;
    return age > 5 && age < 110 ? `${y}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}` : null;
  }

  // "12/04/17 995", "l2-O4-1995": the date after "DOB", allowing the usual misreads of a phone photo
  function fuzzyDate(raw) {
    const fixed = raw.replace(/[oO]/g, "0").replace(/[lI|]/g, "1").replace(/[sS]/g, "5").replace(/B/g, "8").replace(/\s+/g, "");
    const m = fixed.match(/(\d{1,2})[\/\-.](\d{1,2})[\/\-.](\d{4,5})/);
    if (!m) return null;
    let years = [m[3]];
    if (m[3].length === 5) years = [...m[3]].map((_, i) => m[3].slice(0, i) + m[3].slice(i + 1));  // one stray digit
    for (const y of years) {
      if (/^(19|20)\d\d$/.test(y)) { const d = plausible(+y, +m[2], +m[1]); if (d) return d; }
    }
    return null;
  }

  function analyse(text) {
    const t = text.replace(/[|]/g, "1");
    const low = t.toLowerCase();
    let kind = null;
    const aadhaar = (t.match(/\b\d{4}\s?\d{4}\s?\d{4}\b/g) || []).map((x) => x.replace(/\s/g, "")).find((x) => /^[2-9]/.test(x) && verhoeff(x));
    if (aadhaar) kind = "aadhaar";
    const mrz = t.replace(/ /g, "").match(/P<IND[A-Z<]+\s*\n?\s*([A-Z0-9<]{9})\d IND(\d{6})/) || t.replace(/ /g, "").match(/[A-Z0-9<]{9}\dIND(\d{6})\d[MF<]/);
    if (mrz || /\bP<IND/.test(t.replace(/ /g, ""))) kind = kind || "passport";
    if (/\b[A-Z]{2}[- ]?\d{2}[- ]?(19|20)\d{2}[- ]?\d{7}\b/.test(t)) kind = kind || "dl";
    if (/\b[A-Z]{3}\d{7}\b/.test(t) && /elect/i.test(t)) kind = kind || "voter";
    if (/\b[A-Z]{5}\d{4}[A-Z]\b/.test(t) && /income tax|permanent account/i.test(t)) kind = kind || "pan";
    if (!kind) {
      if (/aadhaa?r|unique identification/.test(low)) kind = "aadhaar";
      else if (/passport/.test(low)) kind = "passport";
      else if (/driving lic/.test(low)) kind = "dl";
      else if (/election commission|elector/.test(low)) kind = "voter";
    }
    const hits = WORDS.filter((w) => low.includes(w)).length;

    // Date of birth: next to "DOB / Date of Birth / Birth", else "Year of Birth", else the passport's MRZ, else the
    // earliest believable date on the card (issue / validity dates are later)
    let dob = null;
    const after = t.match(/(?:d\.?\s?o\.?\s?b|date of birth|birth)\s*[:.]?\s*([^\n]{4,24})/i);
    if (after) dob = fuzzyDate(after[1]);
    if (!dob) {
      const yob = t.match(/year of birth[^0-9]{0,10}((?:19|20)\d{2})/i);
      if (yob) dob = plausible(+yob[1], 1, 1);
    }
    if (!dob && mrz && mrz[mrz.length - 1]) {
      const s = mrz[mrz.length - 1], yy = +s.slice(0, 2), y = yy > (new Date().getFullYear() % 100) ? 1900 + yy : 2000 + yy;
      dob = plausible(y, +s.slice(2, 4), +s.slice(4, 6));
    }
    if (!dob) {
      const all = [...t.matchAll(/\b(\d{1,2})[\/\-.](\d{1,2})[\/\-.]((?:19|20)\d{2})\b/g)]
        .map((m) => plausible(+m[3], +m[2], +m[1])).filter(Boolean).sort();
      if (all.length && (kind || hits >= 2)) dob = all[0];
    }
    const isId = !!kind && kind !== "pan" ? true : hits >= 3 || (hits >= 2 && !!dob);
    return { is_id: isId || kind === "pan", dob, kind };
  }

  async function check(file, onStep) {
    if (/pdf$/i.test(file.type) || /\.pdf$/i.test(file.name)) return { pdf: true };
    if (!/^image\//.test(file.type)) return { failed: true };
    try {
      const c = await canvasOf(file);
      onStep && onStep("qr");
      const qr = await readQr(c);
      if (qr) return { qr };
      onStep && onStep("text");
      let found = analyse(await readText(c));
      if (!found.is_id) {  // taken sideways?
        const turned = await canvasOf(file, 90);
        const again = analyse(await readText(turned));
        if (again.is_id) found = again;
      }
      return { ocr: found };
    } catch (e) {
      return { failed: true, error: String(e && e.message || e).slice(0, 120) };
    }
  }

  window.IdCheck = { check, analyse, verhoeff, readQr, canvasOf };
})();
