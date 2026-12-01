"""Tickets: raise, move on, who is told, the list's order, the pop-up, the bell's feed, room blocks, repeats."""

import time
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from cluster.models import Item, Membership
from core.models import Room, RoomBlock, RoomType

from . import services
from .models import Note, Notice, Ticket, add_months

S = Ticket.Status


def person(username, item, role=Membership.Role.DESK, first=""):
    u = get_user_model().objects.create_user(username, password="test-pass-123456", first_name=first)
    Membership.objects.create(user=u, item=item, role=role)
    return u


class TicketTests(TestCase):
    def setUp(self):
        self.bsr = Item.objects.get(is_default=True)
        self.satish = person("satish", self.bsr, Membership.Role.MANAGER, "Satish")
        self.ramesh = person("ramesh", self.bsr, Membership.Role.VIEWER, "Ramesh")
        self.due = timezone.now() + timedelta(days=1)

    def raise_(self, **kw):
        args = dict(kind="plumbing", description="Geyser not heating", assigned_to=self.ramesh, due_at=self.due)
        args.update(kw)
        return services.create(self.bsr, self.satish, **args)[0]

    # ── who hears what ──

    def test_raising_tells_the_assignee_only(self):
        t = self.raise_()
        self.assertEqual(list(Notice.objects.values_list("user__username", flat=True)), ["ramesh"])
        self.assertIn("Satish gave you", Notice.objects.get().text)
        self.assertTrue(t.notes.filter(event=True, text__contains="raised the ticket").exists())

    def test_status_and_notes_go_to_the_other_side(self):
        t = self.raise_()
        Notice.objects.all().delete()
        services.set_status(t, self.ramesh, S.RESOLVED)  # assignee marks it → creator hears
        self.assertEqual(Notice.objects.get().user, self.satish)
        self.assertIn("marked it resolved", Notice.objects.get().text)
        Notice.objects.all().delete()
        services.add_note(t, self.satish, "Still dripping a bit")  # creator replies → assignee hears
        self.assertEqual(Notice.objects.get().user, self.ramesh)
        Notice.objects.all().delete()
        services.add_note(t, self.ramesh, "Plumber coming at 10")  # assignee notes → creator hears
        self.assertEqual(Notice.objects.get().user, self.satish)

    def test_reassign_tells_new_and_old_person(self):
        t = self.raise_()
        mahesh = person("mahesh", self.bsr)
        Notice.objects.all().delete()
        services.reassign(t, self.satish, mahesh)
        self.assertEqual(set(Notice.objects.values_list("user__username", flat=True)), {"mahesh", "ramesh"})

    def test_closing_a_repeating_ticket_makes_the_next(self):
        t = self.raise_(repeat="3")
        nxt = services.set_status(t, self.satish, S.CLOSED)
        self.assertEqual(nxt.status, S.OPEN)
        self.assertEqual(nxt.due_at, add_months(t.due_at, 3))
        self.assertIsNone(services.set_status(t, self.satish, S.CLOSED))  # same status: nothing more
        services.set_status(t, self.satish, S.OPEN)
        self.assertIsNone(services.set_status(t, self.satish, S.CLOSED))  # closed again: no second copy
        self.assertEqual(Ticket.objects.count(), 2)

    def test_add_months_keeps_month_end(self):
        d = timezone.now().replace(year=2027, month=1, day=31)
        self.assertEqual((add_months(d, 1).month, add_months(d, 1).day), (2, 28))
        self.assertEqual(add_months(d, 12).year, 2028)

    # ── room kept out of bookings ──

    def test_room_blocked_until_closed(self):
        rt = RoomType.objects.create(name="AC")
        room = Room.objects.create(number="304", room_type=rt)
        t = services.create(self.bsr, self.satish, kind="electrical", description="AC trips", assigned_to=self.ramesh,
                            due_at=self.due, room_id=room.pk, room_label="304", block_room=True)[0]
        block = RoomBlock.objects.get(pk=t.block_id)
        self.assertEqual(block.room, room)
        services.set_status(t, self.ramesh, S.RESOLVED)
        self.assertTrue(RoomBlock.objects.filter(pk=block.pk).exists())  # resolved isn't checked yet
        services.set_status(t, self.satish, S.CLOSED)
        self.assertFalse(RoomBlock.objects.filter(pk=block.pk).exists())  # started today → gone

    # ── pages ──

    def test_list_hides_closed_and_sorts_by_urgency_then_date(self):
        now = timezone.now()
        low_soon = self.raise_(description="low soon", urgency=3, due_at=now + timedelta(hours=2))
        urgent_late = self.raise_(description="urgent later", urgency=1, due_at=now + timedelta(days=3))
        urgent_soon = self.raise_(description="urgent soon", urgency=1, due_at=now + timedelta(hours=5))
        working = self.raise_(description="being done")
        services.set_status(working, self.ramesh, S.PROGRESS)
        closed = self.raise_(description="all done")
        services.set_status(closed, self.satish, S.CLOSED)
        self.client.force_login(self.satish)
        mine = self.client.get("/tickets/").content.decode()  # default: open tickets given to me (none for Satish)
        self.assertIn("Nothing open is given to you", mine)
        html = self.client.get("/tickets/?show=active").content.decode()
        self.assertNotIn("all done", html)
        self.assertIn("1 closed ticket hidden", html)
        order = [html.index(t.description) for t in (urgent_soon, urgent_late, low_soon, working)]
        self.assertEqual(order, sorted(order))
        self.assertLess(html.index(">Open <"), html.index(">In progress <"))
        self.assertIn("all done", self.client.get("/tickets/?show=closed").content.decode())
        self.assertIn(urgent_soon.description, self.client.get(f"/tickets/?show=all&q=T-{urgent_soon.pk}").content.decode())
        # Ramesh's default list: only his open / in-progress ones
        services.set_status(low_soon, self.ramesh, S.RESOLVED)
        self.client.force_login(self.ramesh)
        html = self.client.get("/tickets/").content.decode()
        self.assertIn("urgent soon", html)
        self.assertIn("being done", html)
        self.assertNotIn("low soon", html)  # resolved: waiting for Satish to close it

    def test_raise_view_and_assignee_moves_it_on(self):
        self.client.force_login(self.satish)
        self.assertContains(self.client.get("/tickets/new/"), "What is it about?")
        r = self.client.post("/tickets/new/", {"kind": "other", "other": "", "description": "Lift stuck",
                                               "assigned_to": self.ramesh.pk, "due_at": "2030-01-01T10:00", "urgency": "1"})
        self.assertContains(r, "Say what it is about")
        r = self.client.post("/tickets/new/", {"kind": "other", "other": "Lift", "description": "Lift stuck",
                                               "assigned_to": self.ramesh.pk, "due_at": "2030-01-01T10:00", "urgency": "1",
                                               "tell": "on"})
        t = Ticket.objects.get()
        self.assertRedirects(r, f"/tickets/{t.pk}/?tell=1", fetch_redirect_response=False)
        self.assertEqual((t.title, t.urgency, t.created_by), ("Other · Lift", 1, self.satish))
        # the maintenance person ("view only") can move it on and add notes
        self.client.force_login(self.ramesh)
        page = self.client.get(f"/tickets/{t.pk}/", HTTP_REFERER="http://testserver/tickets/?show=active&type=other")
        self.assertContains(page, "Mark resolved")
        self.assertContains(page, 'href="/tickets/?show=active&amp;type=other">‹ Tickets')
        self.assertFalse(Notice.objects.filter(user=self.ramesh, read=False).exists())  # opening it reads its notices
        self.client.post(f"/tickets/{t.pk}/", {"action": "status", "status": "resolved"})
        self.client.post(f"/tickets/{t.pk}/", {"action": "note", "text": "Reset the lift controller"})
        t.refresh_from_db()
        self.assertEqual(t.status, S.RESOLVED)
        self.assertEqual(Notice.objects.filter(user=self.satish).count(), 2)
        self.assertTrue(Note.objects.filter(ticket=t, text="Reset the lift controller", by=self.ramesh).exists())

    def test_header_has_search_bell_and_new_buttons(self):
        self.client.force_login(self.satish)
        html = self.client.get("/").content.decode()
        self.assertIn('class="hdr-search"', html)
        self.assertIn("+ New ticket", html)
        self.assertIn("+ New stay", html)
        self.assertIn("data-bell", html)
        self.assertNotIn("side-search", html)
        self.assertNotIn("sidebar-new", html)

    def test_popup_on_visit_then_every_4_hours(self):
        self.raise_()
        self.client.force_login(self.ramesh)
        self.assertContains(self.client.get("/"), "waiting for you")
        self.assertNotContains(self.client.get("/"), "waiting for you")  # not on every page
        self.assertFalse(self.client.get("/properties/tickets/feed/").json()["popup"])
        s = self.client.session
        s["tickets_popup_at"] = time.time() - 4 * 3600 - 1
        s.save()
        self.assertTrue(self.client.get("/properties/tickets/feed/").json()["popup"])
        self.assertIn("waiting for you", self.client.get("/properties/tickets/popup/").json()["html"])
        self.assertEqual(self.client.get("/properties/tickets/popup/").json()["html"], "")  # shown: next in 4 h

    def test_no_popup_without_tickets(self):
        self.client.force_login(self.satish)  # raised it, but it's Ramesh's
        self.raise_()
        self.assertNotContains(self.client.get("/"), "waiting for you")

    def test_feed_brings_new_notices_once(self):
        self.client.force_login(self.satish)
        first = self.client.get("/properties/tickets/feed/").json()
        t = self.raise_()
        services.set_status(t, self.ramesh, S.PROGRESS)
        d = self.client.get(f"/properties/tickets/feed/?after={first['last']}").json()
        self.assertEqual(d["unread"], 1)
        self.assertEqual(len(d["new"]), 1)
        self.assertIn("started work", d["new"][0]["text"])
        self.assertEqual(self.client.get(f"/properties/tickets/feed/?after={d['last']}").json()["new"], [])
        r = self.client.get(d["new"][0]["url"])
        self.assertRedirects(r, f"/tickets/{t.pk}/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/properties/tickets/feed/").json()["unread"], 0)

    def test_other_property_tickets_stay_apart(self):
        other = Item.objects.create(code="pgtwo", name="BSR Ladies PG", kind=Item.Kind.PG, schema="item_pgtwo")
        outsider = person("outsider", other)
        t = self.raise_()
        services.create(other, outsider, kind="kitchen", description="Gas cylinder", assigned_to=outsider,
                        due_at=self.due)
        self.client.force_login(outsider)
        self.assertEqual(self.client.get(f"/tickets/{t.pk}/").status_code, 403)  # no access to BSR Corridors
        html = self.client.get("/properties/tickets/?show=active").content.decode()
        self.assertIn("Gas cylinder", html)
        self.assertNotIn("Geyser not heating", html)
        # the group list shows every property the person works at, with its name
        Membership.objects.create(user=outsider, item=self.bsr, role=Membership.Role.DESK)
        html = self.client.get("/properties/tickets/?show=active").content.decode()
        self.assertIn("Geyser not heating", html)
        self.assertIn("BSR Ladies PG", html)
        # the BSR Corridors list shows only its own
        self.assertNotIn("Gas cylinder", self.client.get("/tickets/").content.decode())
