"""Self check-in: the guest's link — every guest's ID proof and date of birth (21+), re-upload replaces, delete (Drive
too), returning guests verify the ID on record, and the owners get a notice that opens the stay."""

import gzip
import io
import json
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, TransactionTestCase
from PIL import Image

from cluster.models import Item, Membership
from core import selfcheckin as sc
from core import services
from core.models import IdPhoto, Stay, StayGuest
from tickets.models import Notice

from .test_core import make_guest, make_rooms, stay

PW = "test-pass-123456"


def photo(colour="white"):
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), colour).save(buf, "PNG")
    return SimpleUploadedFile("id.png", buf.getvalue(), content_type="image/png")


def years_ago(n):
    t = services.today()
    return date(t.year - n, 1, 1)


class SelfCheckinTests(TestCase):
    def setUp(self):
        _, _, self.rooms = make_rooms()
        self.owner = get_user_model().objects.create_user("satish", password=PW, first_name="Satish")
        Membership.objects.create(user=self.owner, item=Item.objects.get(is_default=True), role=Membership.Role.OWNER)
        self.g = make_guest("Bindu", phone="+91 94939 99852")
        self.s = stay(self.g, self.rooms["101"], 1, 2, num_guests=2)
        self.url = f"/checkin/{sc.token(self.s)}/"
        self.guest = Client()  # not signed in
        ids = (f"drive-{n}" for n in range(1, 100))
        self.up = mock.patch("core.gdrive.upload_file", side_effect=lambda *a: next(ids))
        mock.patch("core.gdrive.is_configured", return_value=True).start()
        self.rm = mock.patch("core.gdrive.delete_file")
        self.fetch = mock.patch("core.gdrive.fetch", return_value=b"\xff\xd8\xffjpeg")
        self.upload, self.delete = self.up.start(), self.rm.start()
        self.fetch.start()
        self.addCleanup(mock.patch.stopall)

    def send(self, url=None):
        return self.guest.post(url or self.url, {"action": "send", "consent": "1"}, follow=True)

    def save(self, n, files=(), **data):
        body = {"action": "save", "n": n, "id_type": "aadhaar", **data}
        if files:
            body["files"] = list(files)
        return self.guest.post(self.url, body, follow=True)

    def test_link_opens_without_login_and_wrong_link_is_404(self):
        self.assertContains(self.guest.get(self.url), "Self check-in")
        self.assertEqual(self.guest.get("/checkin/123:bad/").status_code, 404)

    def test_every_guest_needed_only_id_type_and_file_then_send_notifies_owner(self):
        page = self.guest.get(self.url).content.decode()
        for asked in ('name="dob"', 'name="address"', 'name="name"'):
            self.assertNotIn(asked, page)  # on the ID itself — the desk reads them there
        self.assertIn('accept="image/*"', page)  # 📷 Photo: gallery / camera
        self.assertIn('accept="application/pdf,.pdf"', page)  # 📄 Document
        self.save(1, [photo("red"), photo("blue")])
        r = self.guest.post(self.url, {"action": "send", "consent": "1"}, follow=True)
        self.assertContains(r, "Still needed: Guest 2")
        self.save(2, [photo("green")], id_type="passport")
        self.assertEqual(StayGuest.objects.get(stay=self.s, position=2).id_type, "passport")
        self.assertEqual(self.s.id_photos.filter(person="Guest 2").count(), 1)
        self.assertEqual(self.s.id_photos.count(), 3)
        self.guest.post(self.url, {"action": "send", "consent": "1"})
        self.s.refresh_from_db()
        self.assertIsNotNone(self.s.self_checkin_at)
        n = Notice.objects.get(user=self.owner)
        self.assertIn("ID proofs for 2 guests", n.text)
        self.assertEqual(n.url, f"/stays/{self.s.pk}/#id-photos")
        # The owner sees what each guest sent on the stay page — and checks name, age and address on the ID
        self.client.force_login(self.owner)
        page = self.client.get(f"/stays/{self.s.pk}/").content.decode()
        self.assertIn("Self check-in", page)
        self.assertIn("check the name, age (21+) and address on the ID", page)

    def test_under_21_allowed_but_desk_and_owner_alerted(self):
        StayGuest.objects.create(stay=self.s, position=2, name="Sita", dob=years_ago(19))
        self.save(1, [photo("red")], checks=json.dumps([{"ocr": {"is_id": True, "dob": years_ago(30).isoformat(), "kind": "aadhaar"}}]))
        self.save(2, [photo("green")], checks=json.dumps([{"ocr": {"is_id": True, "dob": years_ago(19).isoformat()}}]))
        self.assertTrue(IdPhoto.objects.filter(person="Sita").exists())
        self.send()
        self.assertIn("⚠ Sita under 21", Notice.objects.get(user=self.owner).text)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(f"/stays/{self.s.pk}/"), "⚠ under 21")

    def test_phone_check_results_kept_and_shown(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        from core import idcheck
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        fields = [b"V2", b"0", b"112320190312145513245", b"Sita Devi", b"15-08-1996", b"F", b"D/O Ram", b"Hyderabad", b"",
                  b"12-3", b"Kondapur", b"500084", b"Kondapur", b"Telangana", b"Main Road", b"Serilingampally", b"Kondapur", b"9852"]
        body = b"\xff".join(fields) + b"\xff" + b"\x00" * 20
        blob = gzip.compress(body + key.sign(body, padding.PKCS1v15(), hashes.SHA256()))
        qr = str(int.from_bytes(blob, "big"))
        # Main guest: text read on the phone (a hint) · Guest 2: an Aadhaar QR signed by "UIDAI" (the test key)
        self.save(1, [photo("red")], checks=json.dumps([{"ocr": {"is_id": True, "dob": "1990-05-01", "kind": "aadhaar"}}]))
        with mock.patch("core.idcheck._keys", return_value=[key.public_key()]):
            self.save(2, [photo("green")], checks=json.dumps([{"qr": qr}]))
        g2 = StayGuest.objects.get(stay=self.s, position=2)
        self.assertEqual((g2.name, g2.dob), ("Sita Devi", date(1996, 8, 15)))  # UIDAI's own name and birth date
        self.assertEqual(IdPhoto.objects.get(person="Sita Devi").checked, idcheck.VERIFIED)
        self.g.refresh_from_db()
        self.assertEqual(self.g.dob, date(1990, 5, 1))
        # The same QR without UIDAI's key (a forged one): read, but flagged
        r = idcheck.evaluate({"qr": qr})
        self.assertEqual(r.check, idcheck.QR_READ)
        self.assertIn("may be fake", r.note)
        self.send()
        self.client.force_login(self.owner)
        page = self.client.get(f"/stays/{self.s.pk}/").content.decode()
        self.assertIn("✓ Aadhaar verified with UIDAI", page)
        self.assertIn("Read from the photo", page)
        self.assertNotIn("not checked", Notice.objects.get(user=self.owner).text)
        guest_page = self.guest.get(self.url).content.decode()
        self.assertIn("✓ Aadhaar checked with UIDAI", guest_page)

    def test_not_an_id_sent_anyway_is_flagged(self):
        self.save(1, [photo("red")], checks=json.dumps([{"ocr": {"is_id": False}, "anyway": True}]))
        self.save(2, [photo("green")], checks=json.dumps([{"ocr": {"is_id": True, "kind": "dl"}}]))
        self.assertIn("the hotel will check it", self.guest.get(self.url).content.decode())
        self.send()
        self.assertIn("⚠ 1 ID not checked", Notice.objects.get(user=self.owner).text)
        self.client.force_login(self.owner)
        page = self.client.get(f"/stays/{self.s.pk}/").content.decode()
        self.assertIn("Couldn’t be read as an ID", page)
        self.assertIn("Looks like driving licence", page)
        self.assertIn('src="/static/js/idcheck.js"', self.guest.get(self.url).content.decode())

    def test_box_has_id_link_and_check_in_page_only(self):
        self.client.force_login(self.owner)
        page = self.client.get(f"/stays/{self.s.pk}/").content.decode()
        box = page.split('class="sc-box-actions"')[1].split("</div>")[0]
        self.assertIn(">Send self check-in<", box)
        from core.models import MessageTemplate
        saved = MessageTemplate.objects.get(name="Self check-in")  # added by a migration, editable like the others
        self.assertIn(f'href="/stays/{self.s.pk}/whatsapp/?t={saved.pk}"', box)  # the app's WhatsApp route
        self.assertIn(f"/stays/{self.s.pk}/whatsapp/?t={saved.pk}", page.split('class="sc-box-actions"')[1].split("</div>", 1)[1])  # and in the WhatsApp section
        from urllib.parse import unquote_plus
        text = unquote_plus(self.client.get(f"/stays/{self.s.pk}/whatsapp/?t={saved.pk}")["Location"])
        self.assertIn("Dear Bindu", text)
        self.assertIn("/s/", text)  # the short self check-in link
        Stay.objects.filter(pk=self.s.pk).update(status=Stay.Status.CHECKED_OUT)
        r = self.client.get(f"/stays/{self.s.pk}/whatsapp/?t={saved.pk}", follow=True)
        self.assertContains(r, "no self check-in link to send")
        self.assertNotIn("web.whatsapp.com", box)
        self.assertIn(">Open check-in page<", box)
        for gone in ("?t=checkin", ">Caretaker<", "Copy link", "Open guest page"):
            self.assertNotIn(gone, box)

    def test_reupload_replaces_and_delete_removes_from_drive(self):
        self.save(1, [photo("red")])
        first = IdPhoto.objects.get()
        self.save(1, [photo("blue")])
        self.assertEqual(IdPhoto.objects.count(), 1)
        self.assertNotEqual(IdPhoto.objects.get().pk, first.pk)
        self.assertFalse(IdPhoto.objects.filter(pk=first.pk).exists())
        self.delete.assert_not_called()  # a draft was never in Drive
        new = IdPhoto.objects.get()
        self.assertEqual(self.guest.get(f"{self.url}file/{new.pk}/").status_code, 200)  # the guest sees their own
        self.guest.post(self.url, {"action": "delete", "photo": new.pk})
        self.assertFalse(IdPhoto.objects.exists())
        # Once sent (in Drive), deleting removes it from Drive too
        self.save(1, [photo("green")])
        self.save(2, [photo("white")])
        self.send()
        sent = IdPhoto.objects.get(person="Bindu")
        self.guest.post(self.url, {"action": "delete", "photo": sent.pk})
        self.delete.assert_called_with(sent.file_id)

    def test_returning_guest_verifies_id_on_record(self):
        self.save(1, [photo("red")])
        self.save(2, [photo("green")], name="Sita")
        self.send()
        Stay.objects.filter(pk=self.s.pk).update(status=Stay.Status.CHECKED_OUT)
        later = stay(self.g, self.rooms["102"], 10, 2, num_guests=2)
        url = f"/checkin/{sc.token(later)}/"
        page = self.guest.get(url).content.decode()
        self.assertIn("Please verify", page)
        self.assertIn("Yes — Sita", page)
        # On record: "please verify" first; the upload fields stay folded under "Not yours…? Upload a new ID"
        self.assertEqual((page.count("Not yours, or the ID has changed?"), page.count("Someone new?")), (1, 1))
        self.assertNotIn('class="sc-form-wrap" open', page)
        earlier = IdPhoto.objects.first()
        self.assertIn(f"{url}file/{earlier.pk}/", page)  # shown, so the guest can check it's theirs
        self.assertEqual(self.guest.get(f"{url}file/{earlier.pk}/").status_code, 200)
        other = stay(make_guest("Someone", phone="+91 90000 11111"), self.rooms["103"], 10, 2)
        self.assertEqual(self.guest.get(f"/checkin/{sc.token(other)}/file/{earlier.pk}/").status_code, 404)
        self.guest.post(url, {"action": "use", "n": 1, "person": "Bindu"})
        self.guest.post(url, {"action": "use", "n": 2, "person": "Sita"})
        later = Stay.objects.select_related("guest").get(pk=later.pk)
        slots = sc.slots(later)
        self.assertTrue(all(s.done for s in slots), [(s.person, s.files, s.age) for s in slots])
        self.assertEqual(IdPhoto.objects.count(), 2)  # nothing uploaded again

        # An ID on record from the earlier stay can't be deleted from the link (no 🗑 either) — only a new one added
        p = slots[0].files[0]
        self.assertNotIn(f'name="photo" value="{p.pk}"', self.guest.get(url).content.decode())
        self.assertContains(self.guest.post(url, {"action": "delete", "photo": p.pk}, follow=True), "on record")
        self.assertTrue(later.photo_links.filter(photo=p).exists())
        self.assertTrue(self.s.photo_links.filter(photo=p).exists())
        self.delete.assert_not_called()

    def test_returning_guest_with_a_new_companion_keeps_the_earlier_one(self):
        self.save(1, [photo("red")])
        self.save(2, [photo("green")], name="Sita")
        self.send()
        Stay.objects.filter(pk=self.s.pk).update(status=Stay.Status.CHECKED_OUT)
        later = stay(self.g, self.rooms["102"], 10, 2, num_guests=2)
        url = f"/checkin/{sc.token(later)}/"
        self.guest.post(url, {"action": "use", "n": 1, "person": "Bindu"})
        self.url = url
        self.save(2, [photo("blue")])  # someone new as guest 2
        self.send(url)
        sita = IdPhoto.objects.get(person="Sita")
        self.assertTrue(self.s.photo_links.filter(photo=sita).exists())  # still on the first stay
        self.assertFalse(Stay.objects.get(pk=later.pk).photo_links.filter(photo=sita).exists())
        self.assertEqual(IdPhoto.objects.count(), 3)
        self.delete.assert_not_called()

    def test_verified_closes_the_link_and_can_be_opened_again(self):
        self.save(1, [photo("red")])
        self.save(2, [photo("green")])
        self.send()
        desk = Client()
        desk.force_login(self.owner)
        page = desk.get(f"/stays/{self.s.pk}/").content.decode()
        self.assertIn("Verified — close the link", page)
        desk.post(f"/stays/{self.s.pk}/sc-verify/")
        self.s.refresh_from_db()
        self.assertIsNotNone(self.s.self_checkin_verified_at)
        self.assertEqual(self.s.self_checkin_verified_by, "Satish")
        page = self.guest.get(self.url).content.decode()
        self.assertIn("Your IDs have been verified by the hotel", page)
        self.assertIn("contact the reception", page)
        self.assertNotIn('value="delete"', page)
        before = IdPhoto.objects.count()
        r = self.save(1, [photo("blue")])
        self.assertContains(r, "contact the reception")
        p = IdPhoto.objects.first()
        self.guest.post(self.url, {"action": "delete", "photo": p.pk})
        self.assertEqual(IdPhoto.objects.count(), before)
        self.assertIn("link closed", desk.get(f"/stays/{self.s.pk}/").content.decode())
        desk.post(f"/stays/{self.s.pk}/sc-reopen/")
        self.s.refresh_from_db()
        self.assertIsNone(self.s.self_checkin_verified_at)
        self.guest.get(self.url)  # the last message shown
        self.assertNotIn("verified by the hotel", self.guest.get(self.url).content.decode())

    def test_desk_upload_cannot_be_deleted_by_the_guest(self):
        from core.views.photos import _link
        p = IdPhoto.objects.create(guest=self.g, stay=self.s, person="Bindu", file_id="drive-x", name="desk.jpg")
        _link(self.s, p)
        self.guest.post(self.url, {"action": "delete", "photo": p.pk})
        self.assertTrue(self.s.photo_links.filter(photo=p).exists())

    def test_closed_after_check_out(self):
        Stay.objects.filter(pk=self.s.pk).update(status=Stay.Status.CHECKED_OUT)
        r = self.save(1, [photo("red")])
        self.assertContains(r, "can’t be changed")
        self.assertFalse(IdPhoto.objects.exists())

    # ID files are saved at once and go to Drive in the background (core/drivequeue.py)

    def test_kept_back_until_sent_then_uploaded_in_background(self):
        from django.test import override_settings
        from core import drivequeue
        from core.models import PendingFile
        with override_settings(DRIVE_INLINE=False), self.captureOnCommitCallbacks(execute=False) as later:
            r = self.save(1, [photo("red")])
        self.assertContains(r, "Saved")
        self.assertEqual((len(later), self.upload.call_count), (0, 0))  # a draft: nothing goes to Drive yet
        p = IdPhoto.objects.get()
        self.assertEqual((p.sent, p.file_id, PendingFile.objects.count()), (False, "", 1))
        page = self.guest.get(f"{self.url}file/{p.pk}/")  # the guest sees it at once
        self.assertEqual(page.status_code, 200)
        self.assertEqual(drivequeue.drain(), 0)  # drafts never go up
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(f"/stays/{self.s.pk}/"), f"/id-photos/{p.pk}/")  # the desk: not yet
        # A draft deleted never reaches Drive
        self.save(2, [photo("green")])
        g2 = IdPhoto.objects.get(person="Guest 2")
        self.guest.post(self.url, {"action": "delete", "photo": g2.pk})
        self.assertFalse(IdPhoto.objects.filter(pk=g2.pk).exists())
        self.save(2, [photo("blue")])
        # Sent: the desk sees them, and they go to Drive in the background
        with override_settings(DRIVE_INLINE=False), self.captureOnCommitCallbacks(execute=False) as later:
            r = self.send()
        self.assertTrue(later)  # the upload starts once the send is saved (in the background)
        self.upload.assert_not_called()
        self.assertContains(r, "Sent successfully")  # the popup: Update or Close
        self.assertContains(r, "data-sc-update")
        self.assertTrue(all(IdPhoto.objects.values_list("sent", flat=True)))
        self.assertContains(self.client.get(f"/stays/{self.s.pk}/"), f"/id-photos/{p.pk}/")
        self.assertEqual(drivequeue.drain(), 2)
        self.assertEqual(sorted(IdPhoto.objects.values_list("file_id", flat=True)), ["drive-1", "drive-2"])
        self.delete.assert_not_called()
        self.assertNotContains(self.guest.get(self.url), "Sent successfully")  # only right after sending

    def test_failed_upload_kept_and_retried(self):
        from core import drivequeue
        from core.models import PendingFile
        self.upload.side_effect = RuntimeError("Drive down")
        self.save(1, [photo("red")])
        self.save(2, [photo("green")])
        self.assertContains(self.send(), "Sent successfully")  # the guest isn't told about Drive
        self.assertEqual(sorted(PendingFile.objects.values_list("tries", "error")), [(1, "Drive down")] * 2)
        self.upload.side_effect = lambda *a: "drive-9"
        self.assertEqual(drivequeue.drain(), 2)
        self.assertEqual(set(IdPhoto.objects.values_list("file_id", flat=True)), {"drive-9"})

    def test_unsent_drafts_dropped_after_a_week(self):
        from datetime import timedelta
        from django.utils import timezone
        from core import drivequeue
        self.save(1, [photo("red")])
        IdPhoto.objects.update(created_at=timezone.now() - timedelta(days=8))
        self.assertEqual(drivequeue.drop_stale_drafts(), 1)
        self.assertFalse(IdPhoto.objects.exists())

    def test_verifying_id_on_record_never_asks_birth_date_or_address_again(self):
        self.save(1, [photo("red")])
        self.save(2, [photo("green")])
        self.send()
        Stay.objects.filter(pk=self.s.pk).update(status=Stay.Status.CHECKED_OUT)
        type(self.g).objects.filter(pk=self.g.pk).update(dob=None, address="")  # saved before birth dates were kept
        later = stay(self.g, self.rooms["102"], 10, 2, num_guests=1)
        url = f"/checkin/{sc.token(later)}/"
        page = self.guest.get(url).content.decode()
        verify = page.split('class="sc-verify"')[1].split("</form>")[0]
        self.assertNotIn('name="dob"', verify)
        self.assertNotIn('name="address"', verify)
        r = self.guest.post(url, {"action": "use", "n": 1, "person": "Bindu"}, follow=True)
        self.assertContains(r, "is used for this stay")
        later = Stay.objects.select_related("guest").get(pk=later.pk)
        self.assertTrue(sc.slots(later)[0].done)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(f"/stays/{later.pk}/"), "ID on record verified")

class BackgroundThreadTests(TransactionTestCase):
    """The real thing: the request commits, a background thread puts the file in Drive."""
    serialized_rollback = True  # keeps BSR Corridors' cluster item (made by a migration)

    def test_thread_uploads_after_commit(self):
        import time
        from django.test import override_settings
        from core.models import PendingFile
        _, _, rooms = make_rooms()
        s = stay(make_guest("Bindu", phone="+91 94939 99852"), rooms["101"], 1, 2, num_guests=1)
        url = f"/checkin/{sc.token(s)}/"
        with override_settings(DRIVE_INLINE=False), \
                mock.patch("core.gdrive.is_configured", return_value=True), \
                mock.patch("core.gdrive.upload_file", return_value="drive-bg") as up:
            guest = Client()
            r = guest.post(url, {"action": "save", "n": 1, "id_type": "aadhaar", "files": [photo("red")]}, follow=True)
            self.assertContains(r, "Saved")
            up.assert_not_called()  # kept back until sent
            guest.post(url, {"action": "send", "consent": "1"})
            for _ in range(50):
                if IdPhoto.objects.filter(file_id="drive-bg").exists():
                    break
                time.sleep(0.1)
            up.assert_called_once()
        self.assertEqual(IdPhoto.objects.get().file_id, "drive-bg")
        self.assertFalse(PendingFile.objects.exists())
