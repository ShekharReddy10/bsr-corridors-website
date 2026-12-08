"""The WhatsApp message with the guest's self check-in link (editable like the others, under Edit messages)."""

from django.db import migrations

BODY = (
    "Dear {guest},\n\n"
    "Welcome to {hotel}! To save time at the desk, please send the ID proof of every guest before you arrive — "
    "Aadhaar, passport, driving licence or voter ID (a photo of the front and back):\n\n"
    "{checkin_link}\n\n"
    "If you have stayed with us before, just verify the ID we already have.\n\n"
    "Thank you.")


def forwards(apps, schema_editor):
    MessageTemplate = apps.get_model("core", "MessageTemplate")
    if not MessageTemplate.objects.filter(body__contains="{checkin_link}").exists():
        last = MessageTemplate.objects.order_by("-sort_order").values_list("sort_order", flat=True).first() or 0
        MessageTemplate.objects.create(name="Self check-in", body=BODY, sort_order=last + 1)


def backwards(apps, schema_editor):
    apps.get_model("core", "MessageTemplate").objects.filter(name="Self check-in", body=BODY).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0048_id_photo_check")]
    operations = [migrations.RunPython(forwards, backwards)]
