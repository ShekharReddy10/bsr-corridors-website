"""Self check-in: the guest's link — every guest's ID proof and date of birth (21+), re-upload replaces, delete (Drive
too), returning guests verify the ID on record, and the owners get a notice that opens the stay."""

import io
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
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
        self.rm = mock.patch("core.gdrive.delete_file")
        self.fetch = mock.patch("core.gdrive.fetch", return_value=b"\xff\xd8\xffjpeg")
        self.upload, self.delete = self.up.start(), self.rm.start()
        self.fetch.start()
        self.addCleanup(mock.patch.stopall)

    def save(self, n, files=(), **data):
        body = {"action": "save", "n": n, "id_type": "aadhaar", "dob": years_ago(30).isoformat(), **data}
        if n == 1:
            body.setdefault("address", "Gachibowli, Hyderabad")
        if files:
            body["files"] = list(files)
        return self.guest.post(self.url, body, follow=True)

    def test_link_opens_without_login_and_wrong_link_is_404(self):
        self.assertContains(self.guest.get(self.url), "Self check-in")
        self.assertEqual(self.guest.get("/checkin/123:bad/").status_code, 404)

    def test_every_guest_needed_21_plus_then_send_notifies_owner(self):
        self.save(1, [photo("red"), photo("blue")])
        r = self.save(2, [photo("green")], name="Sita", dob=years_ago(19).isoformat())
        self.assertContains(r, "21 or older")
        self.assertFalse(IdPhoto.objects.filter(person="Sita").exists())
        r = self.guest.post(self.url, {"action": "send", "consent": "1"}, follow=True)
        self.assertContains(r, "Still needed: Guest 2")
        self.save(2, [photo("green")], name="Sita")
        self.assertEqual(StayGuest.objects.get(stay=self.s, position=2).name, "Sita")
        self.assertEqual(self.s.id_photos.count(), 3)
        self.guest.post(self.url, {"action": "send", "consent": "1"})
        self.s.refresh_from_db()
        self.assertIsNotNone(self.s.self_checkin_at)
        n = Notice.objects.get(user=self.owner)
        self.assertIn("ID proofs for 2 guests", n.text)
        self.assertEqual(n.url, f"/stays/{self.s.pk}/#id-photos")
        self.g.refresh_from_db()
        self.assertEqual(self.g.address, "Gachibowli, Hyderabad")
        # The owner sees what each guest sent on the stay page
        self.client.force_login(self.owner)
        page = self.client.get(f"/stays/{self.s.pk}/").content.decode()
        self.assertIn("Self check-in", page)
        self.assertIn("age 30", page)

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
        self.assertEqual(self.guest.get(f"{url}file/{IdPhoto.objects.first().pk}/").status_code, 404)  # earlier: private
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
