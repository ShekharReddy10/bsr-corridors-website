"""Checking a guest's ID proof (self check-in). The guest's phone does the reading (static/js/idcheck.js — free, the
photo never leaves the hotel's own system): it reads the Aadhaar QR code, or the ID's text, and sends what it found
with the upload. Here:

  * an Aadhaar Secure QR code is decoded and its digital signature checked against UIDAI's public keys
    (core/uidai_certs/) — then the name, date of birth and address are UIDAI's own, and can't be faked;
  * an old-style Aadhaar QR (plain XML, not signed) gives name and date / year of birth — "read", not "verified";
  * otherwise the phone's text reading says whether it looks like an ID and which date of birth it saw — a hint for
    the desk, never proof (the phone could be lying), so it only fills a date of birth nobody gave.
"""

import json
import re
import zlib
from dataclasses import dataclass, field
from datetime import date
from functools import cache
from pathlib import Path

CERT_DIR = Path(__file__).resolve().parent / "uidai_certs"
MAX_QR = 6000  # digits; an Aadhaar Secure QR is ~2,500–4,500

# IdPhoto.check
VERIFIED, QR_READ, TEXT_READ, LOOKS_ID, UNCHECKED = "verified", "qr", "read", "id", "unchecked"
RANK = {VERIFIED: 4, QR_READ: 3, TEXT_READ: 2, LOOKS_ID: 1, UNCHECKED: 0, "": 0}


@dataclass
class Result:
    check: str = UNCHECKED
    note: str = ""
    dob: date | None = None
    year_only: bool = False
    name: str = ""
    address: str = ""
    gender: str = ""
    extra: dict = field(default_factory=dict)


@cache
def _keys() -> list:
    from cryptography import x509
    keys = []
    for p in sorted(CERT_DIR.glob("*.cer")):
        raw = p.read_bytes()
        try:
            cert = x509.load_der_x509_certificate(raw)
        except ValueError:
            cert = x509.load_pem_x509_certificate(raw)
        keys.append(cert.public_key())
    return keys


def _signed_by_uidai(data: bytes, signature: bytes, keys=None) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    for key in (keys if keys is not None else _keys()):
        try:
            key.verify(signature, data, padding.PKCS1v15(), hashes.SHA256())
            return True
        except (InvalidSignature, ValueError, TypeError):
            continue
    return False


def parse_date(text: str) -> tuple[date | None, bool]:
    """'12-04-1995', '12/04/1995', '1995-04-12' → (date, False); '1995' (year of birth only) → (1 Jan 1995, True)."""
    text = (text or "").strip()
    if m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text):
        d, mth, y = map(int, m.groups())
    elif m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", text):
        y, mth, d = map(int, m.groups())
    elif re.fullmatch(r"(19|20)\d{2}", text):
        return date(int(text), 1, 1), True
    else:
        return None, False
    try:
        found = date(y, mth, d)
    except ValueError:
        return None, False
    return (found, False) if 1900 <= found.year <= date.today().year else (None, False)


def secure_qr(digits: str, keys=None) -> Result | None:
    """An Aadhaar Secure QR (a long number). None if it isn't one."""
    if not digits.isdigit() or len(digits) > MAX_QR:
        return None
    n = int(digits)
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    try:
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)
        data = d.decompress(raw, 200_000)  # never more than 200 KB
    except zlib.error:
        return None
    if len(data) < 300 or data.count(b"\xff") < 15:
        return None
    signed, signature = data[:-256], data[-256:]
    parts = data.split(b"\xff")
    v2 = parts[0][:1] == b"V"  # 2022+ letters start with a version ("V2", …)
    names = ["ref", "name", "dob", "gender", "co", "district", "landmark", "house", "location", "pincode",
             "po", "state", "street", "subdistrict", "vtc"]
    fields = parts[2:2 + len(names)] if v2 else parts[1:1 + len(names)]
    f = {k: v.decode("iso-8859-1").strip() for k, v in zip(names, fields)}
    dob, year_only = parse_date(f.get("dob", ""))
    address = ", ".join(x for x in (f.get(k, "") for k in ("co", "house", "street", "landmark", "location", "vtc",
                                                              "po", "subdistrict", "district", "state", "pincode")) if x)
    ok = _signed_by_uidai(signed, signature, keys)
    return Result(VERIFIED if ok else QR_READ,
                  "Aadhaar QR checked with UIDAI's signature" if ok else "⚠ Aadhaar QR's signature doesn't match UIDAI's — may be fake, compare with the card",
                  dob, year_only, f.get("name", ""), address, f.get("gender", ""), {"last4": f.get("ref", "")[:4]})


def xml_qr(text: str) -> Result | None:
    """Old Aadhaar letters (before 2019): the QR is plain XML — readable, but not signed."""
    if "<PrintLetterBarcodeData" not in text or len(text) > MAX_QR:
        return None
    attrs = dict(re.findall(r'(\w+)="([^"]*)"', text))
    dob, year_only = parse_date(attrs.get("dob", "") or attrs.get("yob", ""))
    address = ", ".join(x for x in (attrs.get(k, "") for k in ("co", "house", "street", "lm", "loc", "vtc", "po",
                                                                  "subdist", "dist", "state", "pc")) if x)
    return Result(QR_READ, "Old Aadhaar QR read (not signed — compare with the card)", dob, year_only,
                  attrs.get("name", ""), address, attrs.get("gender", ""), {"last4": attrs.get("uid", "")[-4:]})


KINDS = {"aadhaar": "Aadhaar", "passport": "passport", "dl": "driving licence", "voter": "voter ID", "pan": "PAN card"}


def evaluate(check: dict | None) -> Result:
    """What the phone sent for one file → the check kept with it."""
    if not isinstance(check, dict):
        return Result(UNCHECKED, "Not checked — look at the ID")
    if check.get("pdf"):
        return Result(UNCHECKED, "PDF — not checked, look at the ID")
    qr = str(check.get("qr") or "")[:MAX_QR + 10]
    if qr and (r := secure_qr(qr.strip()) or xml_qr(qr)):
        return r
    ocr = check.get("ocr") if isinstance(check.get("ocr"), dict) else {}
    if ocr.get("is_id"):
        dob, year_only = parse_date(str(ocr.get("dob") or ""))
        kind = KINDS.get(str(ocr.get("kind") or ""), "an ID")
        if dob:
            return Result(TEXT_READ, f"Read from the photo: looks like {kind} — compare with the card", dob, year_only)
        return Result(LOOKS_ID, f"Looks like {kind}, but no date of birth was read — check the age on the ID")
    if check.get("anyway"):
        return Result(UNCHECKED, "⚠ Couldn’t be read as an ID (guest sent it anyway) — look at it carefully")
    return Result(UNCHECKED, "Not checked — look at the ID")


def checks_from(raw: str) -> list:
    try:
        out = json.loads(raw or "[]")
    except ValueError:
        return []
    return out if isinstance(out, list) else []
