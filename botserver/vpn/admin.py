from django.contrib import admin

from .models import OpenVpnServer, OpenVpnUser, Payment, TelegramUser


@admin.register(TelegramUser)
class TelegramUserAdmin(admin.ModelAdmin):
    list_display = ("telegram_id", "username", "first_name", "last_name", "created_at", "updated_at")
    search_fields = ("telegram_id", "username", "first_name", "last_name")
    ordering = ("-created_at",)


@admin.register(OpenVpnServer)
class OpenVpnServerAdmin(admin.ModelAdmin):
    list_display = ("name", "base_url", "description", "created_at", "updated_at")
    search_fields = ("name", "base_url", "description")
    ordering = ("name",)


@admin.register(OpenVpnUser)
class OpenVpnUserAdmin(admin.ModelAdmin):
    list_display = (
        "profile_nickname",
        "client_name",
        "server",
        "telegram_user",
        "status",
        "paid",
        "executed",
        "created_at",
        "updated_at",
    )
    list_filter = ("status", "paid", "executed", "server")
    search_fields = ("profile_nickname", "client_name", "telegram_user__telegram_id")
    ordering = ("-created_at",)


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("id", "subscription", "provider", "amount", "status", "created_at", "updated_at")
    list_filter = ("status", "provider")
    search_fields = ("subscription__profile_nickname", "subscription__client_name")
    ordering = ("-created_at",)
