"""Self check-in: the guest's link — every guest's ID proof and date of birth (21+), re-upload replaces, delete (Drive
too), returning guests verify the ID on record, and the owners get a notice that opens the stay."""

import io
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

    def test_birth_date_on_record_under_21_refused(self):
        StayGuest.objects.create(stay=self.s, position=2, name="Sita", dob=years_ago(19))
        r = self.save(2, [photo("green")])
        self.assertContains(r, "21 or older")
        self.assertFalse(IdPhoto.objects.filter(person="Sita").exists())

    def test_send_welcome_has_welcome_caretaker_and_id_link(self):
        from core.models import MessageTemplate
        MessageTemplate.objects.all().delete()
        MessageTemplate.objects.create(name="Welcome", body="Welcome {guest} to {hotel}!", on_check_in=True)
        MessageTemplate.objects.create(name="Caretaker contact", body="Caretaker: Amirul, +91 90000 00000")
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(f"/stays/{self.s.pk}/"), "Send welcome")
        r = self.client.get(f"/stays/{self.s.pk}/whatsapp/?t=welcome-id")
        from urllib.parse import unquote_plus
        text = unquote_plus(r["Location"])
        self.assertIn("Welcome Bindu", text)
        self.assertIn("Caretaker: Amirul", text)
        self.assertIn("Please verify or upload the ID proof", text)
        self.assertLess(text.index("Welcome Bindu"), text.index("Caretaker"))

    def test_reupload_replaces_and_delete_removes_from_drive(self):
        self.save(1, [photo("red")])
        first = IdPhoto.objects.get()
        self.save(1, [photo("blue")])
        self.assertEqual(IdPhoto.objects.count(), 1)
        self.assertNotEqual(IdPhoto.objects.get().pk, first.pk)
        self.delete.assert_called_with(first.file_id)
        new = IdPhoto.objects.get()
        self.assertEqual(self.guest.get(f"{self.url}file/{new.pk}/").status_code, 200)  # the guest sees their own
        self.guest.post(self.url, {"action": "delete", "photo": new.pk})
        self.assertFalse(IdPhoto.objects.exists())
        self.delete.assert_called_with(new.file_id)

    def test_returning_guest_verifies_id_on_record(self):
        self.save(1, [photo("red")])
        self.save(2, [photo("green")], name="Sita")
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

        # Deleting the earlier ID from the new stay only unticks it (the old stay keeps its record)
        p = slots[0].files[0]
        self.guest.post(url, {"action": "delete", "photo": p.pk})
        self.assertTrue(IdPhoto.objects.filter(pk=p.pk).exists())
        self.assertFalse(later.photo_links.filter(photo=p).exists())

    def test_closed_after_check_out(self):
        Stay.objects.filter(pk=self.s.pk).update(status=Stay.Status.CHECKED_OUT)
        r = self.save(1, [photo("red")])
        self.assertContains(r, "can’t be changed")
        self.assertFalse(IdPhoto.objects.exists())

    # ID files are saved at once and go to Drive in the background (core/drivequeue.py)

    def test_saved_now_uploaded_later_and_deletable_meanwhile(self):
        from django.test import override_settings
        from core import drivequeue
        from core.models import PendingFile
        with override_settings(DRIVE_INLINE=False), self.captureOnCommitCallbacks(execute=False) as later:
            r = self.save(1, [photo("red")])
        self.assertContains(r, "Saved")
        self.upload.assert_not_called()  # nobody waited for Drive
        self.assertEqual(len(later), 1)  # the background upload, started once the request is saved
        p = IdPhoto.objects.get()
        self.assertEqual((p.file_id, PendingFile.objects.count()), ("", 1))
        page = self.guest.get(f"{self.url}file/{p.pk}/")  # viewable before it is in Drive
        self.assertEqual(page.status_code, 200)
        self.assertTrue(b"".join(page.streaming_content if page.streaming else [page.content]))
        self.assertEqual(drivequeue.drain(), 1)
        p.refresh_from_db()
        self.assertEqual((p.file_id, PendingFile.objects.count()), ("drive-1", 0))
        # A file deleted before its upload never reaches Drive
        with override_settings(DRIVE_INLINE=False), self.captureOnCommitCallbacks(execute=False):
            self.save(2, [photo("green")], name="Sita")
        sita = IdPhoto.objects.get(person="Sita")
        self.guest.post(self.url, {"action": "delete", "photo": sita.pk})
        self.assertFalse(PendingFile.objects.exists())
        self.assertEqual(drivequeue.drain(), 0)
        self.delete.assert_not_called()
        self.assertEqual(self.upload.call_count, 1)

    def test_failed_upload_kept_and_retried(self):
        from core import drivequeue
        from core.models import PendingFile
        self.upload.side_effect = RuntimeError("Drive down")
        self.assertContains(self.save(1, [photo("red")]), "Saved")  # the guest isn't told about Drive
        pf = PendingFile.objects.get()
        self.assertEqual((pf.tries, pf.error), (1, "Drive down"))
        self.upload.side_effect = lambda *a: "drive-9"
        self.assertEqual(drivequeue.drain(), 1)
        self.assertEqual(IdPhoto.objects.get().file_id, "drive-9")


    def test_verifying_id_on_record_never_asks_birth_date_or_address_again(self):
        self.save(1, [photo("red")])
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
            r = Client().post(url, {"action": "save", "n": 1, "id_type": "aadhaar", "dob": years_ago(30).isoformat(),
                                    "address": "Gachibowli", "files": [photo("red")]}, follow=True)
            self.assertContains(r, "Saved")
            for _ in range(50):
                if IdPhoto.objects.filter(file_id="drive-bg").exists():
                    break
                time.sleep(0.1)
            up.assert_called_once()
        self.assertEqual(IdPhoto.objects.get().file_id, "drive-bg")
        self.assertFalse(PendingFile.objects.exists())
