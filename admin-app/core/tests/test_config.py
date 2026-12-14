"""Live settings (Properties → Config) and the per-property "Booked via" list they drive."""

import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase

from cluster import live_config
from cluster.models import Activity, Config, Item
from core import services
from core.models import Stay

from .test_core import T, make_guest, make_rooms, staff, stay


class ConfigTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("boss", password="boss-password-1")
        self.client.force_login(self.admin)
        self.bsr = Item.objects.get(is_default=True)
        self.h2 = Item.objects.create(code="h2", name="Hotel two", kind=Item.Kind.HOTEL)

    def _save(self, value, key="BOOKED_VIA"):
        return self.client.post("/properties/config/", {"key": key, "action": "save", "value": value})

    def test_default_list_and_a_property_of_its_own(self):
        everyone = ["walk_in", "direct", "airbnb", "agoda", "booking_com", "other"]
        self.assertEqual(live_config.get("BOOKED_VIA"), {"default": ["Airbnb", "Agoda", "Booking.com", "Other"]})
        self.assertEqual([c for c, _ in live_config.source_choices("bsrc")], everyone)
        self.assertEqual([c for c, _ in live_config.source_choices("h2")], everyone)  # not named: the default
        self._save(json.dumps({"default": ["Airbnb", "Agoda", "Booking.com", "Other"], "h2": ["Airbnb", "Agoda"]}))
        self.assertEqual([c for c, _ in live_config.source_choices("h2")], ["walk_in", "direct", "airbnb", "agoda"])
        self.assertEqual([c for c, _ in live_config.source_choices("bsrc")], everyone)
        self.assertContains(self.client.get("/properties/config/"), "BOOKED_VIA")

    def test_saved_at_once_and_back_to_default(self):
        r = self._save(json.dumps({"default": ["Airbnb", "Goibibo"], "h2": ["Agoda"]}))
        self.assertRedirects(r, "/properties/config/", fetch_redirect_response=False)
        self.assertEqual([c for c, _ in live_config.source_choices("bsrc")], ["walk_in", "direct", "airbnb", "goibibo"])
        self.assertEqual(Config.objects.get(key="BOOKED_VIA").updated_by, "boss")
        self.assertTrue(Activity.objects.filter(action="config", summary__contains="Goibibo").exists())
        self.client.post("/properties/config/", {"key": "BOOKED_VIA", "action": "reset"})
        self.assertFalse(Config.objects.exists())
        self.assertIn("agoda", dict(live_config.source_choices("bsrc")))

    def test_wrong_values_are_refused(self):
        for value, says in [("{not json", "Not valid JSON"), ('["Airbnb"]', "Expected dict"),
                            ('{"h2": ["Airbnb"]}', "default"), ('{"default": ["A"], "zzz": ["B"]}', "short code"),
                            ('{"default": []}', "list of names")]:
            r = self._save(value)
            self.assertEqual(r.status_code, 400, value)
            self.assertContains(r, says, status_code=400)
        self.assertFalse(Config.objects.exists())

    def test_other_types(self):
        live_config.CONFIG["TEST_FLAG"] = live_config.Setting("bool", False, "A switch")
        live_config.CONFIG["TEST_LIMIT"] = live_config.Setting("int", 3)
        try:
            self.assertContains(self.client.get("/properties/config/"), "TEST_FLAG")
            self._save("1", key="TEST_FLAG")
            self.assertIs(live_config.get("TEST_FLAG"), True)
            self.assertEqual(self._save("abc", key="TEST_LIMIT").status_code, 400)
            self._save("7", key="TEST_LIMIT")
            self.assertEqual(live_config.get("TEST_LIMIT"), 7)
        finally:
            del live_config.CONFIG["TEST_FLAG"], live_config.CONFIG["TEST_LIMIT"]


class BookedViaFormTests(TestCase):
    def setUp(self):
        self.client.force_login(staff("desk1"))
        _, _, self.rooms = make_rooms()

    def _post(self, source):
        return self.client.post("/stays/new/", {
            "g-phone": "+91 98765 43210", "g-name": "Ravi Kumar", "g-address": "Hyderabad", "g-nationality": "Indian",
            "s-room": self.rooms["101"].pk, "s-check_in": T.isoformat(),
            "s-check_out": (T + timedelta(days=2)).isoformat(), "s-num_guests": 1, "s-total_amount": "3000",
            "s-amount_paid": "0", "s-source": source, "s-host": services.host_names()[0],
            "o-TOTAL_FORMS": "0", "o-INITIAL_FORMS": "0", "o-MIN_NUM_FORMS": "0", "o-MAX_NUM_FORMS": "9"})

    def test_the_form_offers_the_property_list(self):
        page = self.client.get("/stays/new/").content.decode()
        self.assertIn('value="agoda"', page)
        self.assertNotIn('value="makemytrip"', page)  # not in the default list any more
        self.assertEqual(self._post("zzz").status_code, 200)  # not a choice: the form comes back
        self.assertFalse(Stay.objects.exists())
        self._post("agoda")
        s = Stay.objects.get()
        self.assertEqual((s.source, s.get_source_display()), ("agoda", "Agoda"))

    def test_an_old_value_still_reads_and_stays_on_edit(self):
        s = stay(make_guest(), self.rooms["101"], 0, 2, source="makemytrip")
        self.assertEqual(s.get_source_display(), "MakeMyTrip")
        self.assertContains(self.client.get(f"/stays/{s.pk}/edit/"), 'value="makemytrip"')
        self.assertContains(self.client.get("/stays/?source=makemytrip"), "MakeMyTrip")
