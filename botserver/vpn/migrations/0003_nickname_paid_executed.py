from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("vpn", "0002_payment_and_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="openvpnuser",
            name="executed",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="openvpnuser",
            name="paid",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="openvpnuser",
            name="profile_nickname",
            field=models.CharField(default="", max_length=64, unique=True),
            preserve_default=False,
        ),
    ]
