"""Caretaker pages: only theirs, room cleaning (cleaned / guest said no / later), problems → a ticket for the owner,
day-by-day history; and the owner's Housekeeping page with the WhatsApp message to the guest."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from cluster.models import Item, Membership
from core import services
from core.models import Cleaning, Room, Stay
from tickets.models import Notice, Ticket

from .test_core import make_guest, make_rooms, stay

PW = "test-pass-123456"


def person(username, role, first=""):
    u = get_user_model().objects.create_user(username, password=PW, first_name=first)
    Membership.objects.create(user=u, item=Item.objects.get(is_default=True), role=role)
    return u


class CaretakerTests(TestCase):
    def setUp(self):
        self.owner = person("satish", Membership.Role.OWNER, "Satish")
        self.raju = person("raju", Membership.Role.CARETAKER, "Raju")
        _, _, self.rooms = make_rooms()
        self.client.login(username="raju", password=PW)

    def checked_out(self, number="101"):
        s = stay(make_guest(), self.rooms[number], -2, 2)
        services.check_in(s)
        services.check_out(s)
        return s

    def staying(self, number="102", phone="+91 98765 11111"):
        s = stay(make_guest("Arjun", phone=phone, aadhaar="999988887777"), self.rooms[number], -1, 3)
        services.check_in(s)
        return s

    # ── only their pages ──

    def test_caretaker_sees_only_the_caretaker_pages(self):
        for path in ("/", "/stays/", "/rooms/", "/tickets/", "/housekeeping/", "/calendar/"):
            r = self.client.get(path)
            self.assertRedirects(r, "/care/", fetch_redirect_response=False, msg_prefix=path)
        self.assertRedirects(self.client.get("/properties/"), "/care/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/care/").status_code, 200)

    def test_language_is_kept(self):
        self.assertContains(self.client.get("/care/"), "Room cleaning")
        r = self.client.get("/care/language/?to=hi&next=/care/")
        self.assertRedirects(r, "/care/", fetch_redirect_response=False)
        self.assertContains(self.client.get("/care/"), "कमरों की सफ़ाई")

    # ── cleaning ──

    def test_checked_out_room_is_on_the_list_and_cleaned(self):
        self.checked_out("101")
        page = self.client.get("/care/rooms/").content.decode()
        self.assertIn("101", page)
        self.assertIn("Guest left at", page)
        r = self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "cleaned", "time": "00:01"})
        self.assertRedirects(r, "/care/rooms/", fetch_redirect_response=False)
        c = Cleaning.objects.get()
        self.assertEqual((c.kind, c.by, c.by_id, c.day), ("cleaned", "Raju", self.raju.pk, timezone.localdate()))
        self.assertEqual(timezone.localtime(c.at).strftime("%H:%M"), "00:01")
        self.assertFalse(Room.objects.get(pk=self.rooms["101"].pk).needs_cleaning)

    def test_time_never_in_the_future(self):
        self.checked_out("101")
        self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "cleaned", "time": "23:59"})
        self.assertLessEqual(Cleaning.objects.get().at, timezone.now())

    def test_staying_guest_daily_cleaning_and_guest_said_no(self):
        s = self.staying("102")
        page = self.client.get("/care/rooms/").content.decode()
        self.assertIn("clean daily", page)
        self.client.post(f"/care/rooms/{self.rooms['102'].pk}/", {"kind": "declined", "reason": "dnd"})
        c = Cleaning.objects.get()
        self.assertEqual((c.kind, c.reason, c.stay_id), ("declined", "dnd", s.pk))
        page = self.client.get("/care/rooms/?tab=done").content.decode()
        self.assertIn("Do not disturb", page)

    def test_declined_keeps_the_room_to_clean(self):
        self.checked_out("101")
        self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "later"})
        self.assertTrue(Room.objects.get(pk=self.rooms["101"].pk).needs_cleaning)

    def test_nothing_chosen_is_not_saved(self):
        self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {})
        self.assertFalse(Cleaning.objects.exists())

    # ── problems → ticket for the owner ──

    def test_problem_becomes_a_ticket_for_the_owner(self):
        r = self.client.post("/care/problem/", {"room": self.rooms["103"].pk, "what": "water", "note": "Tap dripping",
                                                "urgent": "1"}, HTTP_X_REQUESTED_WITH="fetch")
        t = Ticket.objects.get()
        self.assertEqual(r.json(), {"ok": True, "next": f"/care/problem/{t.pk}/"})
        self.assertEqual((t.kind, t.assigned_to, t.created_by, t.room_label, t.urgency),
                         ("plumbing", self.owner, self.raju, "103", Ticket.Urgency.URGENT))
        self.assertIn("Water / tap — Room 103. Reported by Raju (caretaker).", t.description)
        self.assertIn("Tap dripping", t.description)
        self.assertEqual(Notice.objects.get().user, self.owner)
        page = self.client.get(f"/care/problem/{t.pk}/").content.decode()
        self.assertIn("Sent to the owner", page)
        self.assertIn("Satish", page)
        self.assertContains(self.client.get("/care/"), "Sent to the owner")  # My reports

    def test_property_manager_gets_it_first(self):
        item = Item.objects.get(is_default=True)
        manager = person("mahesh", Membership.Role.MANAGER, "Mahesh")
        item.managed_by = manager
        item.save()
        self.client.post("/care/problem/", {"room": "other", "what": "power"})
        t = Ticket.objects.get()
        self.assertEqual((t.assigned_to, t.room_label, t.kind), (manager, "", "electrical"))

    def test_problem_needs_room_and_what(self):
        r = self.client.post("/care/problem/", {"what": "water"}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.status_code, 400)
        r = self.client.post("/care/problem/", {"room": self.rooms["101"].pk}, HTTP_X_REQUESTED_WITH="fetch")
        self.assertEqual(r.status_code, 400)
        self.assertFalse(Ticket.objects.exists())

    def test_someone_elses_report_is_not_shown(self):
        self.client.post("/care/problem/", {"room": "other", "what": "tv"})
        t = Ticket.objects.get()
        person("sunita", Membership.Role.CARETAKER, "Sunita")
        self.client.login(username="sunita", password=PW)
        self.assertEqual(self.client.get(f"/care/problem/{t.pk}/").status_code, 404)

    # ── history ──

    def test_history_day_by_day(self):
        self.checked_out("101")
        self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "cleaned"})
        self.client.post("/care/problem/", {"room": self.rooms["103"].pk, "what": "ac"})
        page = self.client.get("/care/history/").content.decode()
        self.assertIn("After check-out", page)
        self.assertIn("Problem sent", page)
        y = timezone.localdate() - timedelta(days=1)
        page = self.client.get(f"/care/history/?d={y:%Y-%m-%d}").content.decode()
        self.assertIn("Nothing on this day", page)

    # ── the owner's page ──

    def test_owner_sees_the_day_and_can_tell_the_guest(self):
        self.staying("102")
        self.client.post(f"/care/rooms/{self.rooms['102'].pk}/", {"kind": "cleaned"})
        c = Cleaning.objects.get()
        self.client.login(username="satish", password=PW)
        page = self.client.get("/housekeeping/").content.decode()
        self.assertIn("Tell guest: room cleaned", page)
        self.assertIn('data-phone="919876511111"', page)
        self.assertIn("by Raju", page)
        r = self.client.post(f"/housekeeping/{c.pk}/told/")
        self.assertEqual(r.json(), {"ok": True})
        c.refresh_from_db()
        self.assertIsNotNone(c.guest_told_at)
        self.assertEqual(c.guest_told_by, "Satish")

    def test_no_message_after_check_out(self):
        self.checked_out("101")
        self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "cleaned"})
        self.client.login(username="satish", password=PW)
        page = self.client.get("/housekeeping/").content.decode()
        self.assertIn("After check-out", page)
        self.assertNotIn("Tell guest", page)

    def test_view_only_cannot_mark_told(self):
        self.staying("102")
        self.client.post(f"/care/rooms/{self.rooms['102'].pk}/", {"kind": "cleaned"})
        person("viewer", Membership.Role.VIEWER)
        self.client.login(username="viewer", password=PW)
        self.assertEqual(self.client.get("/housekeeping/").status_code, 200)
        self.assertEqual(self.client.post(f"/housekeeping/{Cleaning.objects.get().pk}/told/").status_code, 403)
        self.assertEqual(self.client.get("/care/").status_code, 403)  # viewers don't clean

    def test_desk_can_mark_rooms_too(self):
        person("desk", Membership.Role.DESK)
        self.client.login(username="desk", password=PW)
        self.assertEqual(self.client.get("/care/rooms/").status_code, 200)
        self.assertEqual(self.client.get("/").status_code, 200)  # and keeps the whole app


class LateCheckOutTests(TestCase):
    """The owner sets a late check-out time; Today, WhatsApp and the caretaker's list all show it."""

    def setUp(self):
        self.owner = person("satish", Membership.Role.OWNER, "Satish")
        self.raju = person("raju", Membership.Role.CARETAKER, "Raju")
        _, _, self.rooms = make_rooms()
        g = make_guest("Arjun", phone="+91 98765 11111", aadhaar="999988887777")
        self.s = stay(g, self.rooms["103"], -2, 2)  # leaves today
        services.check_in(self.s)
        self.client.login(username="satish", password=PW)

    def test_parse_time(self):
        from datetime import time
        self.assertEqual(services.parse_time("10:00 AM"), time(10, 0))
        self.assertEqual(services.parse_time("11 am – 10 pm"), time(11, 0))
        self.assertEqual(services.parse_time("1:30 PM"), time(13, 30))
        self.assertEqual(services.parse_time("12:00 AM"), time(0, 0))
        self.assertEqual(services.parse_time("14:15"), time(14, 15))
        self.assertIsNone(services.parse_time("noon"))

    def test_owner_sets_late_check_out(self):
        from datetime import time
        page = self.client.get(f"/stays/{self.s.pk}/").content.decode()
        self.assertIn("(usual)", page)
        self.client.post(f"/stays/{self.s.pk}/late-checkout/", {"time": "13:00"})
        self.s.refresh_from_db()
        self.assertEqual(self.s.late_check_out, time(13, 0))
        self.assertIn("late check-out 1:00 PM", self.client.get("/").content.decode())
        from core import whatsapp
        self.assertEqual(whatsapp.context(self.s)["check_out_time"], "1:00 PM")
        self.client.post(f"/stays/{self.s.pk}/late-checkout/", {"time": ""})
        self.s.refresh_from_db()
        self.assertIsNone(self.s.late_check_out)
        self.assertIn("leaves 10:00 AM", self.client.get("/").content.decode())

    def test_departing_tomorrow_shows_the_check_out_time(self):
        from datetime import time
        Stay.objects.filter(pk=self.s.pk).update(check_out=self.s.check_out + timedelta(days=1))
        page = self.client.get("/").content.decode()
        tomorrow = page[page.index('id="tomorrow"'):]
        self.assertIn("10:00 AM", tomorrow)
        Stay.objects.filter(pk=self.s.pk).update(late_check_out=time(13, 0))
        page = self.client.get("/").content.decode()
        self.assertIn("late check-out 1:00 PM", page[page.index('id="tomorrow"'):])

    def test_caretaker_sees_check_outs_first_with_the_time(self):
        services.check_out(stay(make_guest("Left", phone="+91 90000 00009", aadhaar="111122223333"),
                                self.rooms["101"], -1, 1) and Stay.objects.get(room=self.rooms["101"]))
        self.client.post(f"/stays/{self.s.pk}/late-checkout/", {"time": "12:30"})
        self.client.login(username="raju", password=PW)
        page = self.client.get("/care/rooms/").content.decode()
        self.assertIn("Check-out today", page)
        self.assertIn("Late check-out · leaves at 12:30 PM", page)
        self.assertLess(page.index("Check-out today"), page.index("Guest left"))  # on top
        self.assertIn("1 check-out today", self.client.get("/care/").content.decode())


class OwnerNoticeTests(TestCase):
    """Owners hear about everything at their property: every ticket change and every room a caretaker updates."""

    def setUp(self):
        self.owner = person("satish", Membership.Role.OWNER, "Satish")
        self.manager = person("mahesh", Membership.Role.MANAGER, "Mahesh")
        self.raju = person("raju", Membership.Role.CARETAKER, "Raju")
        _, _, self.rooms = make_rooms()

    def test_caretaker_room_update_reaches_the_owner(self):
        self.client.login(username="raju", password=PW)
        self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "declined", "reason": "dnd"})
        n = Notice.objects.get(user=self.owner)
        self.assertIn("Raju: Room 101 not cleaned — do not disturb", n.text)
        self.assertFalse(Notice.objects.filter(user=self.manager).exists())  # managers: only tickets they're on
        self.client.login(username="satish", password=PW)
        self.assertRedirects(self.client.get(f"/properties/tickets/updates/{n.pk}/"), "/housekeeping/",
                             fetch_redirect_response=False)
        self.assertContains(self.client.get("/properties/tickets/updates/"), "Room 101 not cleaned")

    def test_owner_hears_tickets_given_to_someone_else(self):
        from tickets import services as ts
        t, _ = ts.create(Item.objects.get(is_default=True), self.manager, kind="plumbing", description="Leak",
                         assigned_to=self.raju, due_at=timezone.now() + timedelta(days=1))
        self.assertEqual(set(Notice.objects.values_list("user__username", flat=True)), {"raju", "satish"})
        Notice.objects.all().delete()
        ts.set_status(t, self.raju, Ticket.Status.RESOLVED)
        self.assertEqual(set(Notice.objects.values_list("user__username", flat=True)), {"mahesh", "satish"})

    def test_owner_does_not_hear_own_action(self):
        from tickets import services as ts
        ts.create(Item.objects.get(is_default=True), self.owner, kind="plumbing", description="Leak",
                  assigned_to=self.owner, due_at=timezone.now() + timedelta(days=1))
        self.assertFalse(Notice.objects.filter(user=self.owner).exists())

    def test_push_device_saved_and_pushed(self):
        from unittest import mock
        from django.test import override_settings
        from tickets.models import PushDevice
        self.client.login(username="satish", password=PW)
        key = self.client.get("/properties/tickets/push/key/").json()["key"]
        self.assertGreater(len(key), 80)
        sub = {"endpoint": "https://push.example/abc", "keys": {"p256dh": "p" * 87, "auth": "a" * 22}}
        r = self.client.post("/properties/tickets/push/", sub, content_type="application/json")
        self.assertEqual(r.json(), {"ok": True})
        self.assertEqual(PushDevice.objects.get().user, self.owner)
        with override_settings(PUSH_INLINE=True), mock.patch("pywebpush.webpush") as wp:
            self.client.login(username="raju", password=PW)
            self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "cleaned"})
        self.assertEqual(wp.call_count, 1)
        self.assertIn("Room 101 cleaned", wp.call_args.kwargs["data"])
        self.client.login(username="satish", password=PW)
        self.client.post("/properties/tickets/push/", {"off": True, "endpoint": sub["endpoint"]},
                         content_type="application/json")
        self.assertFalse(PushDevice.objects.exists())

    def test_gone_device_is_forgotten(self):
        from unittest import mock
        from django.test import override_settings
        from pywebpush import WebPushException
        from tickets.models import PushDevice
        PushDevice.objects.create(user=self.owner, endpoint="https://push.example/x", p256dh="p", auth="a",
                                  origin="https://example.com/")
        gone = WebPushException("gone", response=mock.Mock(status_code=410))
        with override_settings(PUSH_INLINE=True), mock.patch("pywebpush.webpush", side_effect=gone):
            self.client.login(username="raju", password=PW)
            self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "cleaned"})
        self.assertFalse(PushDevice.objects.exists())


class NoCleaningTests(TestCase):
    """The guest doesn't want cleaning: an owner / manager stops it until further notice; the caretaker leaves it."""

    def setUp(self):
        self.owner = person("satish", Membership.Role.OWNER, "Satish")
        self.raju = person("raju", Membership.Role.CARETAKER, "Raju")
        _, _, self.rooms = make_rooms()
        self.s = stay(make_guest("Arjun", phone="+91 98765 11111", aadhaar="999988887777"), self.rooms["102"], -1, 3)
        services.check_in(self.s)

    def test_owner_stops_and_restarts_cleaning(self):
        self.client.login(username="satish", password=PW)
        self.assertContains(self.client.get(f"/stays/{self.s.pk}/"), "stop until further notice")
        self.client.post(f"/stays/{self.s.pk}/no-cleaning/", {"on": "1"})
        self.s.refresh_from_db()
        self.assertTrue(self.s.no_cleaning)
        self.assertEqual(self.s.no_cleaning_by, "Satish")
        self.client.login(username="raju", password=PW)
        self.assertNotContains(self.client.get("/care/rooms/"), ">102<")  # not on the to-clean list
        page = self.client.get("/care/rooms/?tab=all").content.decode()
        self.assertIn("Do not clean", page)
        self.assertIn("until further notice", page)
        self.client.login(username="satish", password=PW)
        self.client.post(f"/stays/{self.s.pk}/no-cleaning/", {"on": "0"})
        self.client.login(username="raju", password=PW)
        self.assertContains(self.client.get("/care/rooms/"), ">102<")

    def test_desk_and_caretaker_cannot_change_it(self):
        person("desk", Membership.Role.DESK)
        self.client.login(username="desk", password=PW)
        self.assertEqual(self.client.post(f"/stays/{self.s.pk}/no-cleaning/", {"on": "1"}).status_code, 403)
        self.client.login(username="raju", password=PW)
        self.client.post(f"/stays/{self.s.pk}/no-cleaning/", {"on": "1"})
        self.s.refresh_from_db()
        self.assertFalse(self.s.no_cleaning)

    def test_check_out_day_still_shows(self):
        Stay.objects.filter(pk=self.s.pk).update(no_cleaning=True, check_out=timezone.localdate())
        self.client.login(username="raju", password=PW)
        self.assertContains(self.client.get("/care/rooms/"), "Check-out today")


class CaretakerWordCountsTests(TestCase):
    """Cleaned by the caretaker = clean. No manager needs to confirm it, even if the check-out is done later."""

    def setUp(self):
        self.raju = person("raju", Membership.Role.CARETAKER, "Raju")
        _, _, self.rooms = make_rooms()
        self.s = stay(make_guest(), self.rooms["101"], -2, 2)  # leaves today
        services.check_in(self.s)

    def test_cleaned_before_the_check_out_is_done_stays_clean(self):
        self.client.login(username="raju", password=PW)
        self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "cleaned"})
        self.assertContains(self.client.get("/care/rooms/?tab=done"), "Cleaned at")
        services.check_out(Stay.objects.get(pk=self.s.pk))  # the desk checks out afterwards
        self.assertFalse(Room.objects.get(pk=self.rooms["101"].pk).needs_cleaning)
        self.assertNotContains(self.client.get("/care/rooms/"), ">101<")

    def test_not_cleaned_goes_on_the_list(self):
        services.check_out(Stay.objects.get(pk=self.s.pk))
        self.assertTrue(Room.objects.get(pk=self.rooms["101"].pk).needs_cleaning)


class StaySearchNewBookingTests(TestCase):
    """Stays: each stay card has "+ New booking" for that guest (e.g. after searching by name or phone)."""

    def setUp(self):
        self.owner = person("satish", Membership.Role.OWNER, "Satish")
        _, _, self.rooms = make_rooms()
        self.g = make_guest("Bindu", phone="+91 94939 99852")
        stay(self.g, self.rooms["103"], -5, 2)
        stay(self.g, self.rooms["103"], -10, 2)
        self.client.login(username="satish", password=PW)

    def test_search_by_name_or_phone_offers_a_new_booking(self):
        for q in ("bindu", "99852"):
            page = self.client.get("/stays/", {"q": q}).content.decode()
            self.assertEqual(page.count(f"/stays/new/?guest={self.g.pk}"), 2)  # in each of her stay cards
        form = self.client.get(f"/stays/new/?guest={self.g.pk}").content.decode()
        self.assertIn(f'value="{self.g.pk}"', form)  # same guest, not a new one


class NameAndBackTests(TestCase):
    """Today greets by first name (never the login name); the group's ticket pages lead back to the property page."""

    def setUp(self):
        self.owner = person("satishk", Membership.Role.OWNER, "")
        make_rooms()
        self.client.login(username="satishk", password=PW)

    def test_greeting_uses_first_name_never_username(self):
        page = self.client.get("/").content.decode()
        self.assertNotIn("satishk", page.split('class="g-only hello"')[1].split("</h1>")[0])
        self.client.post("/settings/password/", {"action": "name", "first_name": "  Satish  "})
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.first_name, "Satish")
        self.assertIn(", Satish</h1>", self.client.get("/").content.decode())

    def test_ticket_pages_lead_back_to_the_property_page(self):
        self.client.get("/rooms/", HTTP_ACCEPT="text/html")
        page = self.client.get("/properties/tickets/").content.decode()
        self.assertIn('class="back-to" href="/rooms/"', page)
        self.client.get("/calendar/", HTTP_ACCEPT="text/html,*/*")
        self.assertIn('href="/calendar/"', self.client.get("/properties/tickets/updates/").content.decode())
        self.client.get("/stays/", HTTP_ACCEPT="*/*")  # a fetch: not remembered
        self.assertIn('href="/calendar/"', self.client.get("/properties/tickets/").content.decode())


class LinenTests(TestCase):
    """Bedsheets, covers & duvet: every 3 nights from the check-in, then from the last change."""

    def setUp(self):
        self.owner = person("satish", Membership.Role.OWNER, "Satish")
        self.raju = person("raju", Membership.Role.CARETAKER, "Raju")
        _, _, self.rooms = make_rooms()
        self.client.login(username="raju", password=PW)

    def staying(self, since, number="102", nights=6):
        s = stay(make_guest("Arjun", phone=f"+91 98765 1111{since}"), self.rooms[number], -since, nights)
        services.check_in(s)
        return s

    def test_due_three_nights_after_check_in(self):
        self.staying(2)
        self.assertNotIn("Change bedsheets", self.client.get("/care/rooms/?tab=all").content.decode())
        Stay.objects.all().delete()
        self.staying(3)
        page = self.client.get("/care/rooms/").content.decode()
        self.assertIn("Change bedsheets, covers &amp; duvet today", page)
        self.assertIn("Bedsheets to change", self.client.get("/care/").content.decode())

    def test_change_counts_from_the_last_change(self):
        s = self.staying(5)
        self.assertIn("Bedsheets due 2 days ago", self.client.get("/care/rooms/").content.decode())
        self.client.post(f"/care/rooms/{self.rooms['102'].pk}/", {"kind": "cleaned", "linen": "1"})
        s.refresh_from_db()
        self.assertEqual(s.linen_at, timezone.localdate())
        self.assertTrue(Cleaning.objects.get().linen)
        page = self.client.get("/care/rooms/?tab=all").content.decode()
        self.assertNotIn("Change bedsheets", page)
        self.assertIn("Bedsheets, covers &amp; duvet changed", page)
        # changed early, after 2 nights: the next one is 3 nights from then
        Stay.objects.filter(pk=s.pk).update(linen_at=timezone.localdate() - timedelta(days=2))
        Cleaning.objects.all().delete()
        nxt = timezone.localdate() + timedelta(days=1)
        self.assertIn(f"Next bedsheet change: {nxt.day}", self.client.get(f"/care/rooms/{self.rooms['102'].pk}/").content.decode())

    def test_not_ticked_or_not_cleaned_keeps_it_due(self):
        s = self.staying(3)
        self.client.post(f"/care/rooms/{self.rooms['102'].pk}/", {"kind": "cleaned"})
        self.client.post(f"/care/rooms/{self.rooms['102'].pk}/", {"kind": "declined", "linen": "1"})
        s.refresh_from_db()
        self.assertIsNone(s.linen_at)
        self.assertIn("Change bedsheets", self.client.get("/care/rooms/").content.decode())

    def test_owner_sees_rooms_to_change(self):
        self.staying(4)
        self.client.login(username="satish", password=PW)
        page = self.client.get("/housekeeping/").content.decode()
        self.assertIn("Bedsheets, covers &amp; duvet — change today", page)
        self.assertIn("1 day late", page)


class CleaningKeptSevenDaysTests(TestCase):
    def setUp(self):
        self.owner = person("satish", Membership.Role.OWNER, "Satish")
        _, _, self.rooms = make_rooms()

    def test_older_records_are_deleted(self):
        from core.views.care import prune_cleanings
        now = timezone.now()
        for days in (0, 6, 7, 30):
            Cleaning.objects.create(room=self.rooms["101"], kind="cleaned", at=now - timedelta(days=days))
        self.assertEqual(prune_cleanings(), 2)
        self.assertEqual(sorted((timezone.localdate() - c.day).days for c in Cleaning.objects.all()), [0, 6])

    def test_day_picker_stops_at_seven_days(self):
        self.client.login(username="satish", password=PW)
        old = timezone.localdate() - timedelta(days=20)
        r = self.client.get(f"/housekeeping/?d={old:%Y-%m-%d}")
        self.assertEqual(r.context["day"], timezone.localdate() - timedelta(days=6))
        self.assertEqual(r.context["prev"], "")


class StaffMoneyTests(TestCase):
    def setUp(self):
        self.owner = person("satish", Membership.Role.OWNER, "Satish")
        self.raju = person("raju", Membership.Role.CARETAKER, "Raju")
        self.client.login(username="satish", password=PW)

    def add(self, amount, reason="", **kw):
        return self.client.post("/housekeeping/money/", {"action": "add", "person": str(self.raju.pk), "amount": amount,
                                                         "reason": reason, **kw})

    def test_note_total_and_settle(self):
        from core.models import StaffAdvance
        self.assertRedirects(self.add("500", "medicine"), "/housekeeping/money/", fetch_redirect_response=False)
        y = timezone.localdate() - timedelta(days=1)
        self.add("1,200", "bus fare home", day=f"{y:%Y-%m-%d}")
        a = StaffAdvance.objects.get(reason="bus fare home")
        self.assertEqual((a.person, a.person_id, a.day, a.by), ("Raju", self.raju.pk, y, "Satish"))
        page = self.client.get("/housekeeping/money/").content.decode()
        self.assertIn("₹1,700", page)
        self.assertIn("₹1,700", self.client.get("/housekeeping/").content.decode())
        self.client.post("/housekeeping/money/", {"action": "settle", "name": "Raju"})
        self.assertFalse(StaffAdvance.objects.filter(settled_at__isnull=True).exists())
        page = self.client.get("/housekeeping/money/").content.decode()
        self.assertIn("Nothing given since the last settle", page)
        self.assertIn("settled", page)
        self.add("300", "food")  # a new period starts from ₹0
        self.assertIn("₹300", self.client.get("/housekeeping/").content.decode())

    def test_bad_amount_is_not_saved(self):
        from core.models import StaffAdvance
        self.add("abc")
        self.add("-5")
        self.assertFalse(StaffAdvance.objects.exists())

    def test_someone_else_by_name(self):
        from core.models import StaffAdvance
        self.client.post("/housekeeping/money/", {"action": "add", "person": "other", "other": "Lakshmi", "amount": "200"})
        self.assertEqual(StaffAdvance.objects.get().person, "Lakshmi")

    def test_desk_and_caretaker_cannot_see_it(self):
        person("desk", Membership.Role.DESK)
        self.client.login(username="desk", password=PW)
        self.assertNotEqual(self.client.get("/housekeeping/money/").status_code, 200)
        self.assertNotIn("Money given to staff", self.client.get("/housekeeping/").content.decode())
        self.client.login(username="raju", password=PW)
        self.assertNotEqual(self.client.get("/housekeeping/money/").status_code, 200)

    def test_salary_shows_what_is_left_to_pay(self):
        from core.models import StaffSalary
        self.add("500")
        self.add("1500")
        self.client.post("/housekeeping/money/", {"action": "salary", "name": "Raju", "salary": "12,000"})
        self.assertEqual(StaffSalary.objects.get().monthly, 12000)
        page = self.client.get("/housekeeping/money/").content.decode()
        self.assertIn("₹2,000", page)
        self.assertIn("₹10,000", page)
        self.assertIn("left to pay <b>₹10,000</b>", self.client.get("/housekeeping/").content.decode())
        self.client.post("/housekeeping/money/", {"action": "settle", "name": "Raju"})
        self.assertIn("left to pay <b>₹12,000</b>", self.client.get("/housekeeping/").content.decode())

    def test_every_caretaker_is_listed_even_with_nothing_given(self):
        page = self.client.get("/housekeeping/money/").content.decode()
        self.assertIn("<h3>Raju</h3>", page)
        self.assertIn('<option value="%d">Raju</option>' % self.raju.pk, page)


class EmptyRoomDailyTests(TestCase):
    """Empty rooms are cleaned every day; a room cleaned today isn't asked again when a guest checks in after it;
    "No answer / didn't open the door" is a reason the caretaker can give."""

    def setUp(self):
        self.raju = person("raju", Membership.Role.CARETAKER, "Raju")
        _, _, self.rooms = make_rooms()
        self.client.login(username="raju", password=PW)

    def state(self, number):
        from core.care_text import TEXTS
        from core.views.care import room_states
        return next(s for s in room_states(TEXTS["en"]) if s["room"].number == number)

    def test_empty_room_cleaned_yesterday_is_on_today_list(self):
        r = self.rooms["103"]
        yesterday = timezone.now() - timedelta(days=1)
        Cleaning.objects.create(room=r, kind=Cleaning.Kind.CLEANED, at=yesterday)
        st = self.state("103")
        self.assertEqual((st["k"], st["empty"]), ("clean", True))
        self.assertContains(self.client.get("/care/rooms/"), "Empty room · clean daily")
        self.client.post(f"/care/rooms/{r.pk}/", {"kind": "cleaned"})
        self.assertEqual(self.state("103")["k"], "done")

    def test_guest_given_the_room_after_cleaning_is_not_asked_again_today(self):
        old = stay(make_guest(), self.rooms["101"], -2, 2)
        services.check_in(old)
        services.check_out(old)
        self.assertEqual(self.state("101")["k"], "clean")
        self.client.post(f"/care/rooms/{self.rooms['101'].pk}/", {"kind": "cleaned"})
        new = stay(make_guest("Next Guest", "+91 90000 33333", "111122223333"), self.rooms["101"], 0, 2)
        services.check_in(new)
        self.assertEqual(self.state("101")["k"], "done")
        self.assertNotContains(self.client.get("/care/rooms/"), f'/care/rooms/{self.rooms["101"].pk}/"')

    def test_no_answer_reason(self):
        s = stay(make_guest(), self.rooms["102"], -1, 3)
        services.check_in(s)
        page = self.client.get(f"/care/rooms/{self.rooms['102'].pk}/")
        self.assertContains(page, "No answer / didn&#x27;t open the door")
        self.client.post(f"/care/rooms/{self.rooms['102'].pk}/", {"kind": "declined", "reason": "noanswer"})
        self.assertEqual(Cleaning.objects.get().reason, "noanswer")
        self.assertEqual(self.state("102")["k"], "no")
