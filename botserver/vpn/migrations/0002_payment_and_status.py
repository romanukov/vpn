from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("vpn", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="openvpnuser",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending_payment", "ожидает оплаты"),
                    ("active", "активна"),
                    ("revoked", "отозвана"),
                ],
                default="pending_payment",
                max_length=20,
            ),
        ),
        migrations.CreateModel(
            name="Payment",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("provider", models.CharField(default="mock", max_length=50)),
                ("amount", models.DecimalField(decimal_places=2, default=0, max_digits=10)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "ожидает"),
                            ("paid", "оплачено"),
                            ("failed", "ошибка"),
                        ],
                        default="pending",
                        max_length=20,
                    ),
                ),
                ("payload", models.JSONField(blank=True, default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "subscription",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="payments",
                        to="vpn.openvpnuser",
                    ),
                ),
            ],
        ),
    ]
