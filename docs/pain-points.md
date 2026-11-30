# BSR Group of Hotels: real scenarios and pain points

Written 30-11-2026 by going through the admin app (hotel and PG pages, phone and computer) and the issues raised while running it.

**How to read this**
- Each row is a real situation at the desk, the pain in the app today, and a suggested fix.
- **Priority**:
  - **P1** means it costs money, loses data or blocks the desk; fix first.
  - **P2** means daily friction.
  - **P3** means nice to have.
- **Status** (updated 30-11-2026):
  - **Done** means fixed and live.
  - **Built (not pushed)** means built and tested; it goes live with the next push.
  - **Exists** means the app already did this; the row was a wrong guess or is answered below.
  - **Partly**, **Kept** and **Open**: see "What's left" at the end.
- Rows marked *(check)* are likely problems I have not confirmed on a real phone or with real data.

---

## 1. Front desk actions (check-in, check-out, extend, shift)

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 1.1 | iPhone (Safari or Chrome): tap **Check out & send message** | The check-out did not happen; only WhatsApp opened | On iPhone the action is sent in a way that finishes in the background, then WhatsApp opens in the same tap. Android works as before. | P1 | Done |
| 1.2 | Guest wants 2 more nights, but their room (302) is booked from tomorrow | The Extend page offered other rooms of the same type only | The Extend page now lists every free room, same type first. The amount for the extra nights is entered on the same page. Other guests and ID files move along, and the "Room shifted" message is offered. | P1 | Done |
| 1.3 | Guest books 15 nights; 102 is free for only 10 | Not possible: the booking failed, so staff had to make 2 bookings by hand | The "Room is booked" pop-up offers **Split the stay**: 102 for 10 nights, then another room for 5. An amount box for each room, one invoice. | P1 | Done |
| 1.4 | AC fails in 202 on day 2; guest moves to 304 | No proper way: staff edited the room, which put all nights in the new room | **Shift room**: dates and price split per room, paid amount carried over, old room freed, both rooms on the invoice, "Room shifted" WhatsApp | P1 | Done |
| 1.5 | Family of 5 arrives; 2 rooms needed for one booking | Separate bookings with separate invoices | **Add a room** links the second room to the stay: one invoice, and the extra room can be given up early | P2 | Done |
| 1.6 | Split or shifted stay: the guest reaches the second-room date | The second room is a separate "Upcoming" stay. Staff must open it and tap **Check in** that day, or it shows as a late arrival. | When the first part is checked out on the shift date, check the guest in to the next part automatically. On the Today page, show it as "Moves to 304 today", not as a new arrival. | P1 | Built (not pushed) |
| 1.7 | Guest leaves early (books 3 nights, leaves after 1) | **Shorten stay** is hidden under *More actions*. Early check-out keeps the full amount; refunding or lowering the total is a separate step. | On an early check-out, ask: "Charge for nights stayed only? New total ₹X". Refund amount shown before the check-out is confirmed. | P2 | Built (not pushed) |
| 1.8 | Guest never arrives (no-show) | Only **Cancel**, so the paid advance is "treated as refunded" and drops out of revenue | Add a **No-show** status: the advance is kept as revenue (or partly refunded), and the room is freed | P1 | Built (not pushed) |
| 1.9 | Late check-out (leaves at 3 PM; checkout time is 11 AM) | No late-checkout charge; staff edit the total by hand | **Late check-out fee** button (half day / full day) on the stay page | P3 | Built (not pushed) |
| 1.10 | Early check-in (arrives at 6 AM; room ready from 12 PM) | Same as 1.9 | Early check-in fee option | P3 | Built (not pushed) |
| 1.11 | Many arrivals together (group of 6 rooms) | Each booking is entered one by one with the same guest details | **Group booking**: one form, many rooms, one lead guest, one invoice or one per room | P2 | Built (not pushed) |
| 1.12 | Wrong button tapped (check-out instead of check-in) | Undo exists but only on the stay page; it isn't offered right after the tap | Show "Undo" in the success message for 1 minute after any check-in or check-out | P3 | Exists |

## 2. Bookings, rooms and the calendar

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 2.1 | A new walk-in booking | Every booking needs the total typed in: no tariff per room type, weekday or weekend rate, or extra-person charge | Add a **rate per room type** (and an optional weekend rate). The booking form fills in nights × rate, and the desk can still change it. | P1 | Built (not pushed) |
| 2.2 | Room is vacant again after a check-out | It stayed "occupied" until a second button was pressed | Check-out frees the room by itself; the calendar shows a "+" on the free night | P1 | Done |
| 2.3 | Room needs cleaning after a check-out | No housekeeping status, so the desk may give a dirty room to a walk-in | Room status after check-out: **Dirty → Cleaned** (one tap by housekeeping). The Today page lists rooms to clean, and "Vacant tonight" shows clean rooms first. | P2 | Built (not pushed) |
| 2.4 | Moving a booking on the calendar | The calendar is view-only; changing a room or dates needs the edit page | Tap a bar to get quick actions: Move room, Extend, Shift, Check in | P2 | Partly |
| 2.5 | Bookings from OTAs (Airbnb, Booking.com, MMT) | Entered by hand, so there's a risk of double booking when the OTA calendar isn't blocked | iCal import/export per room (most OTAs support it) to block dates automatically | P2 | Built (not pushed) |
| 2.6 | Room under maintenance for 3 days | There is a maintenance log, but blocking the room for dates isn't clear on the calendar *(check)* | "Block room" with dates, shown as a grey bar on the calendar | P2 | Built (not pushed) |
| 2.7 | Long monthly guest in a hotel room | Open-ended stays work, but rent is added by hand each month with **Add month's rent** | Add the month's rent automatically on the due day, with a balance reminder | P2 | Built (not pushed) |
| 2.8 | Booking clashes on edit (changing dates of an existing stay) | The split option is offered only for new bookings | Offer split or extend for edits too, or send the user to **Extend** | P3 | Built (not pushed) |

## 3. Money: payments, balance and revenue

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 3.1 | Opening money needed a password and the authenticator code | Two secrets to remember | Authenticator code only | P2 | Done |
| 3.2 | The money unlock lasts 6 hours and the desk shift is 8 to 12 hours | Re-entering the code mid-shift; amounts show as "•••" until then | Let the owner choose the unlock time per person (e.g. a full shift), and show the remaining time on the button | P3 | Kept |
| 3.3 | Guest pays part in cash and part by UPI | Two payment entries, which is fine, but nothing shows the cash in hand at the desk | **Cash drawer**: cash in today minus cash handed to the owner = cash with the desk now. End-of-day handover entry. | P1 | Built (not pushed) |
| 3.4 | End of day: "how much did we collect today?" | Revenue is month-based; there's no one-screen daily close | **Day close** screen: today's check-ins, check-outs, cash and UPI collected, balances pending, expenses paid. Share on WhatsApp to the owner in one tap. | P1 | Built (not pushed) |
| 3.5 | Balance pending when the guest is leaving | The balance appears on the stay page, but check-out doesn't stop or warn strongly | On check-out with a balance: "₹X still due. Record payment now / Send UPI link / Check out anyway (reason)". | P1 | Built (not pushed) |
| 3.6 | Refund of the security deposit or advance | No refund entry for hotel stays (PG has one) | **Refund** button on the stay: a negative payment with a reason, shown on the invoice | P2 | Built (not pushed) |
| 3.7 | Discount at the desk (regular guest) | Staff lower the total; there's no record of what the price was or why | Discount field with a reason; the invoice shows the price, the discount and the total | P3 | Built (not pushed) |
| 3.8 | Owner wants per-room or per-type earnings | Revenue is by month and share; there's no room-occupancy %, average rate or RevPAR | Add occupancy %, average rate per night and earnings by room type to the Revenue page | P3 | Exists |

## 4. Guests, ID files and the law (Form C, police)

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 4.1 | 3 guests in a room, all need Aadhaar | One upload per person | One **Upload all** for everyone, "+ Upload Aadhaar file" | P2 | Done |
| 4.2 | Pick 4 photos from the gallery at once | The picker closed after one file: photos and PDFs were asked for together, so Android opened its Files app | Photos open the phone's photo picker (tick many). A **PDF** link next to it opens the picker for PDFs. | P2 | Done |
| 4.3 | Wrong file uploaded | No delete | **🗑 Delete** under "Delete or change files"; also removed from Drive | P2 | Done |
| 4.4 | More than 2 guests in a room | The form refused more than the room's max | Up to 10 guests | P2 | Done |
| 4.5 | Aadhaar photo is blurred or cut | Found out only later, when needed | After upload, show a large preview with "Looks clear?". Use the phone camera directly (the file picker already allows it). | P3 | Built (not pushed) |
| 4.6 | Police/guest register (C-Form for foreigners, local police register for Indians) | Form C reminder exists; there's no daily guest register export in the police format | **Guest register** export (date, name, address, ID, room, arrival/departure) as a PDF for a date range | P2 | Built (not pushed) |
| 4.7 | Returning guest | Phone lookup fills details, but the old ID files must be re-linked | ID files offered automatically when the same phone is used ("Use earlier ID files") *(partly exists; check)* | P3 | Exists |

## 5. WhatsApp messages

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 5.1 | Guest shifted room | No message | **Room shifted** message, offered after a shift (also after Extend moves the guest) | P2 | Done |
| 5.2 | Every message is one manual tap | No automatic reminders (balance due, check-out tomorrow, review link after leaving) | Same buttons, but grouped on the Today page as a "To send today" checklist that ticks off when sent. Fully automatic sending needs the WhatsApp Business API (paid). | P2 | Built (not pushed) |
| 5.3 | Message opens WhatsApp Web on a computer that's not logged in | Staff lose time | Show "WhatsApp Web not logged in? Use your phone" with a QR code of the message link | P3 | Built (not pushed) |
| 5.4 | Guest replies on WhatsApp ("Is breakfast included?") | Nothing in the app | Quick-reply templates (Wi-Fi, breakfast, location, checkout time) as buttons on the stay page *(templates exist; make them easier to find)* | P3 | Exists |

## 6. Invoices

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 6.1 | Guest wants a check-out time on the invoice | Missing | Check-in and check-out times printed; the invoice number carries them | P2 | Done |
| 6.2 | Corporate guest needs the company name and GSTIN on the invoice | No billing-company fields on the stay *(check)* | "Bill to" company name, GSTIN and address on the stay, printed on the invoice | P2 | Built (not pushed) |
| 6.3 | Guest asks for the invoice weeks later | Must find the stay first | Guest page: list of invoices with "Send on WhatsApp" | P3 | Built (not pushed) |

## 7. Viewing and finding things

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 7.1 | "Which room is Ravi in?" | Search is by phone on the Guests page; the property-level *Find a person* is under Properties | One search box at the top of every page: name, phone, room number or booking reference | P2 | Built (not pushed) |
| 7.2 | The stay page is long on a phone (actions, guest, IDs, payment, invoice, WhatsApp, history) | Scrolling to reach Payment or WhatsApp | Sticky bar at the bottom on phones: **Pay · WhatsApp · Check out · More**. Collapse History and Notes by default. | P2 | Built (not pushed) |
| 7.3 | The Today page is long (arrivals, departures, in-house, vacant, tomorrow, balance due) | Important items are below the fold on phones | Counters at the top (Arriving 3 · Leaving 2 · Due ₹8,400 · Vacant 5) that jump to each list | P2 | Exists |
| 7.4 | Many properties | Switching works, but the property name/colour is easy to miss *(check)* | A bigger property name and colour band in the header, so nobody books in the wrong property | P2 | Built (not pushed) |
| 7.5 | Dates typed in d-m-Y on screen, but the phone date picker uses another format | Mistakes on dates near month ends | Show the weekday next to every date input ("Sat 05-12") as it's chosen | P3 | Built (not pushed) |

## 8. Phone and iPhone use

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 8.1 | Desk works mostly on phones | No "Add to Home Screen" app icon or full-screen mode | Make it installable (web app manifest and icon). It opens like an app, with no browser bar. | P2 | Built (not pushed) |
| 8.2 | Session ends every 8 hours | Log in again mid-shift | "Keep me signed in on this phone" (e.g. 30 days, with the money unlock still short) | P3 | Built (not pushed) |
| 8.3 | Poor network at the desk | A tap seems to do nothing and staff tap again (double payment risk) | Buttons show "Saving…" and can't be tapped twice. Recording the same payment twice within a minute asks "Same payment again?" *(check)*. | P1 | Built (not pushed) |
| 8.4 | WhatsApp pictures not in the gallery on iPhone | Files can't be found when uploading | WhatsApp → Settings → Chats → **Save to Photos** (setting on the phone); or share from WhatsApp to Files | P3 | Explained |

## 9. PG / co-living

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 9.1 | Rent due on the 5th for 40 residents | Reminders are one tap each | "Remind all due" sends one by one with a "Next" button (like *WhatsApp all* for the hotel) | P2 | Built (not pushed) |
| 9.2 | Resident shifts bed or room | *(check)* | Same as hotel Shift room: from a date, with the rent split | P2 | Exists |
| 9.3 | Electricity bill split per room | No meter readings | Meter reading per room per month, with the amount added to the rent | P3 | Open |
| 9.4 | Notice period and deposit refund on move-out | Refund exists; the notice date and deductions are not structured *(check)* | Move-out form: notice given on, last day, deductions (damage, unpaid days), refund amount, receipt | P2 | Exists |

## 10. Owners, users and access

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 10.1 | New manager added for 2 properties; money shows "—" | Unclear why | The owner grants money on *Settings & log → Who can see the money*. The screen should say "Ask the owner to give money access" with the owner's name. | P2 | Built (not pushed) |
| 10.2 | Staff leaves the job | Must remove access per property | One "Remove from all properties" button on the user | P3 | Exists |
| 10.3 | Who changed the price? | The history exists per stay | A filter on the Activity log by person and by action (price changed, payment deleted) | P3 | Exists |

## 11. Data safety

| # | Real scenario | Pain today | Suggested fix | Priority | Status |
|---|---|---|---|---|---|
| 11.1 | Google Drive connection expires | Uploads and invoices fail quietly *(check)* | A red banner on the Today page: "Drive is disconnected: reconnect" | P1 | Built (not pushed) |
| 11.2 | Backup ran? | Backups page exists | "Last backup: today 02:00 ✓" on the Settings page, with a warning if older than 2 days | P2 | Built (not pushed) |

---

## What's left

- **2.4 Calendar quick actions (Partly).** Tapping a bar opens the stay, where every action is. Dragging bars to move a booking is not built.
- **3.2 Money unlock time (Kept).** It stays at 6 hours for everyone, as decided on 28-11-2026. Say if a full-shift option is wanted.
- **5.2 Fully automatic WhatsApp (Partly).** The Today page now ticks off who was messaged today, and PG has "Remind next". Sending with no tap at all needs the paid WhatsApp Business API.
- **9.3 Electricity meter readings (Open).** Not built yet.
- **Notes on the "Exists" rows:**
  - 1.12: Undo check-in and Undo check-out are on the stay page right after the action.
  - 3.8: occupancy % and average rate per night are on the Revenue page.
  - 4.7: "Use earlier ID files" is offered for a returning guest.
  - 5.4: every saved message is a button on the stay page.
  - 7.3: the counters at the top of Today.
  - 9.2: PG "Shift" bed.
  - 9.4: PG move-out with notice, deductions and refund.
  - 10.2: "Switch off" a login covers every property.
  - 10.3: the Activity log can be filtered by action and property.
- **Needs a real phone:**
  - "Add to Home Screen" (8.1)
  - the photo picker (4.2)
  - iPhone check-out (1.1)
  - the booking-site calendar links: paste the link into Airbnb / Booking.com once (2.5)
