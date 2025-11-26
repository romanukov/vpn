from django.db import models


class TelegramUser(models.Model):
    telegram_id = models.BigIntegerField(unique=True)
    username = models.CharField(max_length=255, blank=True)
    first_name = models.CharField(max_length=255, blank=True)
    last_name = models.CharField(max_length=255, blank=True)
    state = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"tg:{self.telegram_id}"


class OpenVpnServer(models.Model):
    name = models.CharField(max_length=50, unique=True)
    base_url = models.URLField()
    api_key = models.CharField(max_length=255)
    description = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name


class SubscriptionStatus(models.TextChoices):
    PENDING_PAYMENT = "pending_payment", "ожидает оплаты"
    ACTIVE = "active", "активна"
    REVOKED = "revoked", "отозвана"


class OpenVpnUser(models.Model):
    telegram_user = models.ForeignKey(
        TelegramUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="vpn_users"
    )
    server = models.ForeignKey(
        OpenVpnServer, on_delete=models.CASCADE, related_name="vpn_users"
    )
    profile_nickname = models.CharField(max_length=64, unique=True)
    client_name = models.CharField(max_length=64)
    password = models.CharField(max_length=255, blank=True)
    ovpn_config = models.TextField(blank=True)
    paid = models.BooleanField(default=False)
    executed = models.BooleanField(default=False)
    status = models.CharField(
        max_length=20,
        choices=SubscriptionStatus.choices,
        default=SubscriptionStatus.PENDING_PAYMENT,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ("server", "client_name")

    def __str__(self):
        return f"{self.server}:{self.client_name} ({self.status})"


class PaymentStatus(models.TextChoices):
    PENDING = "pending", "ожидает"
    PAID = "paid", "оплачено"
    FAILED = "failed", "ошибка"


class Payment(models.Model):
    subscription = models.ForeignKey(
        OpenVpnUser, on_delete=models.CASCADE, related_name="payments"
    )
    provider = models.CharField(max_length=50, default="mock")
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    status = models.CharField(
        max_length=20, choices=PaymentStatus.choices, default=PaymentStatus.PENDING
    )
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"pay#{self.id} {self.status} {self.subscription}"
