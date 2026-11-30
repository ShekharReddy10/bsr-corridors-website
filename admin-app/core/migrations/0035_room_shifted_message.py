"""The WhatsApp message offered after a guest shifts room: from which room, to which, from when."""

from django.db import migrations

BODY = (
    "Dear {guest},\n\n"
    "As discussed, your room at {hotel} has been changed from Room {old_room} to Room {room}, from {shift_date}.\n\n"
    "Your stay continues until {check_out}. Please hand over the key of Room {old_room} at the reception, and let us "
    "know if you need help moving your belongings.\n\n"
    "Thank you.")


def forwards(apps, schema_editor):
    MessageTemplate = apps.get_model("core", "MessageTemplate")
    if not MessageTemplate.objects.filter(name__iexact="Room shifted").exists():
        last = MessageTemplate.objects.order_by("-sort_order").values_list("sort_order", flat=True).first() or 0
        MessageTemplate.objects.create(name="Room shifted", body=BODY, sort_order=last + 1)


def backwards(apps, schema_editor):
    apps.get_model("core", "MessageTemplate").objects.filter(name="Room shifted", body=BODY).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0034_release_left_rooms")]
    operations = [migrations.RunPython(forwards, backwards)]
