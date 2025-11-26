import logging
from io import BytesIO

from django.conf import settings
from django.db.models.signals import post_save
from django.dispatch import receiver
from telegram import Bot, InputFile

from .models import OpenVpnUser, SubscriptionStatus
from .vpn import VpnService, VpnServiceError

logger = logging.getLogger(__name__)


@receiver(post_save, sender=OpenVpnUser)
def activate_subscription(sender, instance: OpenVpnUser, created: bool, **kwargs):
    """Когда подписка оплачена, создаём клиента и шлём конфиг."""
    if not instance.paid or instance.executed:
        return

    try:
        service = VpnService(server=instance.server)
        actual_name, config_text = service.create_client(instance.client_name)
    except VpnServiceError as e:
        logger.exception("Failed to create VPN client after payment", exc_info=e)
        _notify_user(instance, f"Не удалось активировать подписку: {e}")
        return
    except Exception as e:  # network/requests
        logger.exception("Unexpected error creating VPN client", exc_info=e)
        _notify_user(instance, "Не удалось активировать подписку из-за сетевой ошибки. Попробуйте позже.")
        return

    instance.client_name = actual_name
    instance.ovpn_config = config_text
    instance.status = SubscriptionStatus.ACTIVE
    instance.executed = True
    instance.save(update_fields=["client_name", "ovpn_config", "status", "executed", "updated_at"])

    if not instance.telegram_user:
        return
    token = settings.TELEGRAM_BOT_TOKEN
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN not set; cannot send config")
        return

    _send_config(instance, config_text)


def _notify_user(instance: OpenVpnUser, message: str):
    if not instance.telegram_user:
        return
    token = settings.TELEGRAM_BOT_TOKEN
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN not set; cannot notify user")
        return
    bot = Bot(token=token)
    try:
        bot.send_message(chat_id=instance.telegram_user.telegram_id, text=message)
    except Exception as e:
        logger.exception("Failed to notify user", exc_info=e)


def _send_config(instance: OpenVpnUser, config_text: str):
    if not instance.telegram_user:
        return
    token = settings.TELEGRAM_BOT_TOKEN
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN not set; cannot send config")
        return

    bot = Bot(token=token)
    bio = BytesIO(config_text.encode("utf-8"))
    bio.name = f"{instance.client_name}.ovpn"
    caption = f"{instance.server.name}:{instance.client_name} — подписка активирована"
    instructions = (
        "Как поставить OpenVPN Connect и импортировать конфиг:\n"
        "- iOS/Android: установите OpenVPN Connect из App Store/Google Play, нажмите Import Profile, выберите .ovpn.\n"
        "- Windows/macOS: скачайте OpenVPN Connect с openvpn.net, установите, откройте и импортируйте .ovpn.\n"
        "- Linux: установите openvpn, сохраните .ovpn и запустите 'openvpn --config file.ovpn'."
    )
    try:
        bot.send_document(chat_id=instance.telegram_user.telegram_id, document=InputFile(bio), caption=caption)
        bot.send_message(chat_id=instance.telegram_user.telegram_id, text=instructions)
    except Exception as e:
        logger.exception("Failed to send VPN config to user", exc_info=e)
