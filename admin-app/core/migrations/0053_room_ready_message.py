"""The "Room is ready" WhatsApp message: a green button next to Check in (Today page, Arriving today; and the stay page)."""

from django.db import migrations, models

BODY = (
    "Dear {guest},\n\n"
    "Good news — your room {room} at {hotel} is ready! You can check in as soon as you arrive; just come to the "
    "reception.\n\n"
    "We look forward to welcoming you.")


def forwards(apps, schema_editor):
    MessageTemplate = apps.get_model("core", "MessageTemplate")
    if not MessageTemplate.objects.filter(shortcut="arriving").exists():
        last = MessageTemplate.objects.order_by("-sort_order").values_list("sort_order", flat=True).first() or 0
        MessageTemplate.objects.create(name="Room is ready", body=BODY, shortcut="arriving", sort_order=last + 1)


def backwards(apps, schema_editor):
    apps.get_model("core", "MessageTemplate").objects.filter(name="Room is ready", body=BODY).delete()


class Migration(migrations.Migration):
    dependencies = [("core", "0052_self_checkin_verified")]
    operations = [
        migrations.AlterField(
            model_name="messagetemplate", name="shortcut",
            field=models.CharField(blank=True, choices=[
                ("arriving", "Arriving today (next to Check in) — green “room ready” button"),
                ("departing", "Departing today (next to Check out)"), ("tomorrow", "Departing tomorrow"),
                ("balance", "Balance due"), ("checked_out", "Checked out today")],
                help_text="Shows this message as a button next to each guest in that list (one message per list)",
                max_length=20, verbose_name="One-tap button on the Today page"),
        ),
        migrations.RunPython(forwards, backwards),
    ]
