"""Guest register (for the police / local station): everyone who stayed in a date range, as a PDF in the register's
usual columns — arrival, name, address, nationality, ID, room, persons, departure, phone."""

from datetime import date

from django.utils import timezone
from fpdf import FPDF
from fpdf.fonts import FontFace

from .exports import _id, stays_in_range
from .invoice import FONTS


def build(start: date, end: date, hotel: str, full_ids: bool = False) -> bytes:
    stays = [s for s in stays_in_range(start, end) if s.status in ("checked_in", "checked_out") and not s.no_show]
    pdf = FPDF(orientation="L", format="A4")
    pdf.add_font("Mono", "", str(FONTS / "FreeMono.ttf"))
    pdf.add_font("Mono", "B", str(FONTS / "FreeMonoBold.ttf"))
    pdf.set_margins(8, 10, 8)
    pdf.set_auto_page_break(True, 10)
    pdf.add_page()
    pdf.set_font("Mono", "B", 13)
    pdf.cell(0, 7, f"{hotel} — Guest register", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Mono", "", 9)
    pdf.cell(0, 5, f"{start:%d-%m-%Y} to {end:%d-%m-%Y} · {len(stays)} stay(s) · printed "
                   f"{timezone.localtime():%d-%m-%Y %I:%M %p}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_font("Mono", "", 7.5)
    head = ("No", "Arrival", "Name", "Address", "Nationality", "ID", "Room", "Persons", "Departure", "Phone")
    with pdf.table(col_widths=(8, 24, 34, 62, 20, 36, 12, 12, 24, 28), headings_style=FontFace(emphasis="BOLD"),
                   line_height=4.2, text_align="LEFT") as table:
        table.row(head)
        for n, s in enumerate(stays, 1):
            g = s.guest
            arrived = timezone.localtime(s.checked_in_at).strftime("%d-%m-%Y %H:%M") if s.checked_in_at else f"{s.check_in:%d-%m-%Y}"
            left = (timezone.localtime(s.checked_out_at).strftime("%d-%m-%Y %H:%M") if s.checked_out_at
                    else (f"{s.check_out:%d-%m-%Y} (due)" if s.check_out else "staying"))
            others = "; ".join(o.name for o in s.other_guests.all() if o.name)
            name = g.name + (f" + {others}" if others else "")
            ident = f"{g.get_id_type_display()} {_id(g.id_number, full_ids)}".strip()
            if g.is_foreign and g.passport_number:
                ident += f" · Passport {_id(g.passport_number, full_ids)}"
            table.row((str(n), arrived, name, g.address or "", g.nationality or "", ident, s.room.number,
                       str(s.num_guests), left, g.phone or ""))
    return bytes(pdf.output())
