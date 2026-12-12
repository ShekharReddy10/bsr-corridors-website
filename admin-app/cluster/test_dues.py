"""Guest transfers between our hotels (same type only, alerts to both hotels' owners and managers) and money the
properties owe each other (Transfers & dues). Postgres only (a second hotel lives in its own schema)."""

import time
from datetime import timedelta
from decimal import Decimal
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase

from core import services
from core.models import Guest, Room, RoomType, Stay
from tickets.models import Notice

from . import current, dues, provision
from .models import Due, Item, Membership

R = Membership.Role

if connection.vendor == "postgresql":
    current.register(Item(code="hotel2", schema=provision.schema_name("hotel2")))


@skipUnless(connection.vendor == "postgresql", "cluster items need Postgres schemas")
class TransferAndDuesTests(TransactionTestCase):
    serialized_rollback = True
    databases = {"default", "item_hotel2"} if connection.vendor == "postgresql" else {"default"}

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        provision.drop(Item(code="hotel2", schema=provision.schema_name("hotel2")))

    def setUp(self):
        self.bsr = Item.objects.get(is_default=True)
        self.h2 = Item.objects.create(code="hotel2", name="BSR Residency", kind=Item.Kind.HOTEL)
        provision.provision(self.h2)
        self.pg = Item.objects.create(code="ladiespg", name="BSR Ladies PG", kind=Item.Kind.PG)  # not a hotel
        rt = RoomType.objects.create(name="Deluxe")
        self.room = Room.objects.create(number="101", room_type=rt)
        t = services.today()
        self.stay = Stay.objects.create(guest=Guest.objects.create(name="Overbooked Guest", phone="+91 90000 44444"),
                                        room=self.room, check_in=t, check_out=t + timedelta(days=2),
                                        total_amount=Decimal("3000"))
        services.add_payment(self.stay, Decimal("1200"), "upi", day=t)
        self.stay.refresh_from_db()
        U = get_user_model()
        self.desk = U.objects.create_user("desk1", password="x" * 12, first_name="Desk")
        Membership.objects.create(user=self.desk, item=self.bsr, role=R.DESK)
        self.owner2 = U.objects.create_user("owner2", password="x" * 12)
        Membership.objects.create(user=self.owner2, item=self.h2, role=R.OWNER)
        self.manager2 = U.objects.create_user("manager2", password="x" * 12)
        Membership.objects.create(user=self.manager2, item=self.h2, role=R.MANAGER)
        self.owner1 = U.objects.create_user("owner1", password="x" * 12)
        m = Membership.objects.create(user=self.owner1, item=self.bsr, role=R.OWNER)
        m.grant("money")

    def unlock(self, item):
        s = self.client.session
        s[f"money_unlocked:{item.code}"] = time.time() + 3600
        s.save()

    def test_only_hotels_are_offered(self):
        self.client.force_login(self.desk)
        page = self.client.get(f"/stays/{self.stay.pk}/").content.decode()
        self.assertIn('<option value="hotel2">BSR Residency</option>', page)
        self.assertNotIn("ladiespg", page)
        self.assertIn("Another hotel (not ours)", page)
        # a PG can't be chosen even if sent
        self.client.post(f"/stays/{self.stay.pk}/transfer/", {"to": "ladiespg", "reason": "x"})
        self.stay.refresh_from_db()
        self.assertEqual(self.stay.status, Stay.Status.UPCOMING)

    def test_transfer_to_our_hotel_alerts_both_and_records_what_is_owed(self):
        self.client.force_login(self.desk)
        r = self.client.post(f"/stays/{self.stay.pk}/transfer/", {"to": "hotel2", "reason": "overbooked"})
        self.assertRedirects(r, f"/stays/{self.stay.pk}/", fetch_redirect_response=False)
        self.stay.refresh_from_db()
        self.assertEqual((self.stay.status, self.stay.transferred_to, self.stay.transfer_item),
                         (Stay.Status.TRANSFERRED, "BSR Residency", "hotel2"))
        d = Due.objects.get()
        self.assertEqual((d.debtor, d.creditor, d.amount, d.kind, d.stay_id), (self.bsr, self.h2, Decimal("1200"),
                                                                              Due.Kind.TRANSFER, self.stay.pk))
        # owners and managers of the hotel it went to, with a link to book the guest there; not the desk who did it
        to_h2 = Notice.objects.filter(item=self.h2)
        self.assertEqual({n.user for n in to_h2}, {self.owner2, self.manager2})
        n = to_h2.first()
        self.assertIn("Overbooked Guest transferred from", n.text)
        self.assertTrue(n.url.startswith("/p/hotel2/stays/new/?"))
        self.assertTrue(Notice.objects.filter(item=self.bsr, user=self.owner1).exists())
        self.assertFalse(Notice.objects.filter(user=self.desk).exists())
        # the link fills in the booking at the other hotel
        self.client.force_login(self.owner2)
        form = self.client.get(n.url).content.decode()
        self.assertIn('value="Overbooked Guest"', form)
        self.assertIn("Transferred from BSR Corridors", form)

    def test_restoring_the_stay_takes_back_what_was_owed(self):
        self.client.force_login(self.desk)
        self.client.post(f"/stays/{self.stay.pk}/transfer/", {"to": "hotel2"})
        self.client.post(f"/stays/{self.stay.pk}/undo-cancel/")
        self.stay.refresh_from_db()
        self.assertEqual((self.stay.status, self.stay.transfer_item), (Stay.Status.UPCOMING, ""))
        self.assertFalse(Due.objects.exists())

    def test_outside_hotel_still_works(self):
        self.client.force_login(self.desk)
        self.client.post(f"/stays/{self.stay.pk}/transfer/", {"to": "other", "hotel": "Hotel Elsewhere"})
        self.stay.refresh_from_db()
        self.assertEqual((self.stay.transferred_to, self.stay.transfer_item), ("Hotel Elsewhere", ""))
        self.assertFalse(Due.objects.exists())

    def test_money_user_sets_the_amount(self):
        self.client.force_login(self.owner1)
        self.unlock(self.bsr)
        self.client.post(f"/stays/{self.stay.pk}/transfer/", {"to": "hotel2", "pass_on": "1000"})
        self.assertEqual(Due.objects.get().amount, Decimal("1000"))

    def test_dues_page_needs_money_and_shows_balances(self):
        self.client.force_login(self.desk)
        self.assertEqual(self.client.get("/dues/").status_code, 302)  # no money access: to the unlock page
        self.client.force_login(self.owner1)
        self.unlock(self.bsr)
        self.client.post("/dues/", {"action": "add", "direction": "they_owe", "other": "ladiespg", "amount": "500",
                                    "kind": "expense", "reason": "Bedsheets for the PG"})
        self.client.post("/dues/", {"action": "add", "direction": "we_owe", "other": "hotel2", "amount": "2000",
                                    "kind": "other", "reason": "Borrowed towels"})
        self.assertEqual(dues.balance(self.bsr, self.pg), Decimal("-500"))
        self.assertEqual(dues.balance(self.bsr, self.h2), Decimal("2000"))
        page = self.client.get("/dues/").content.decode()
        self.assertIn("We owe them ₹2,000", page)
        self.assertIn("They owe us ₹500", page)
        self.assertTrue(Notice.objects.filter(item=self.h2, user=self.owner2).exists())
        self.assertNotIn("2,000", Notice.objects.filter(item=self.h2).first().text)  # no amounts in alerts
        # part payment, then settle the rest: everything between the two is closed
        self.client.post("/dues/", {"action": "pay", "direction": "we_paid", "other": "hotel2", "amount": "500"})
        self.assertEqual(dues.balance(self.bsr, self.h2), Decimal("1500"))
        self.client.post("/dues/", {"action": "settle", "other": "hotel2"})
        self.assertEqual(dues.balance(self.bsr, self.h2), 0)
        self.assertFalse(dues.between(self.bsr, self.h2).filter(settled_at__isnull=True).exists())
        self.assertEqual(dues.balance(self.bsr, self.pg), Decimal("-500"))  # untouched
