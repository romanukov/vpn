import logging
import re
from functools import partial
from io import BytesIO
from typing import Optional

import requests
from asgiref.sync import sync_to_async
from django.conf import settings
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputFile,
    Update,
)
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from vpn.models import (
    OpenVpnServer,
    OpenVpnUser,
    Payment,
    PaymentStatus,
    SubscriptionStatus,
    TelegramUser,
)
from vpn.vpn import VpnService, VpnServiceError

logger = logging.getLogger(__name__)

CLIENT_NAME_RE = re.compile(r"^[^/\\\\\s\t\n\r]{1,64}$")
INSTRUCTIONS_TEXT = (
    "Как поставить OpenVPN Connect и импортировать конфиг:\n"
    "- iOS/Android: установите OpenVPN Connect из App Store/Google Play, нажмите Import Profile, выберите .ovpn.\n"
    "- Windows/macOS: скачайте OpenVPN Connect с openvpn.net, установите, откройте и импортируйте .ovpn.\n"
    "- Linux: установите openvpn, сохраните .ovpn и запустите 'openvpn --config file.ovpn'."
)

db_sync = partial(sync_to_async, thread_sensitive=True)
NEW_SUB_STATE_KEY = "new_subscription"


def _is_chat_allowed(update: Update) -> bool:
    if not settings.TELEGRAM_ALLOWED_CHATS:
        return True
    chat = update.effective_chat
    return bool(chat and chat.id in settings.TELEGRAM_ALLOWED_CHATS)


def _require_config():
    if not settings.TELEGRAM_BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN не задан")


def _validate_client_name(name: str) -> bool:
    return bool(CLIENT_NAME_RE.match(name))


async def _get_or_create_tg_user(update: Update) -> Optional[TelegramUser]:
    chat = update.effective_chat
    if not chat:
        return None
    user, _ = await db_sync(TelegramUser.objects.update_or_create)(
        telegram_id=chat.id,
        defaults={
            "username": getattr(chat, "username", "") or "",
            "first_name": getattr(chat, "first_name", "") or "",
            "last_name": getattr(chat, "last_name", "") or "",
        },
    )
    return user


async def _update_state(user: TelegramUser, data: dict):
    user.state = data
    await db_sync(user.save)(update_fields=["state", "updated_at"])


async def _reply(update: Update, text: str, reply_markup=None):
    target = update.callback_query.message if update.callback_query else update.message
    if target:
        await target.reply_text(text, reply_markup=reply_markup)


async def _clear_new_state(user: TelegramUser):
    state = user.state or {}
    if NEW_SUB_STATE_KEY in state:
        state.pop(NEW_SUB_STATE_KEY, None)
        await _update_state(user, state)


async def _get_servers_list():
    return await db_sync(lambda: list(OpenVpnServer.objects.values_list("name", flat=True)))()


async def _servers_list_text() -> str:
    servers = await _get_servers_list()
    return ", ".join(servers) if servers else "нет"


async def _get_server(name: str) -> OpenVpnServer:
    try:
        return await db_sync(OpenVpnServer.objects.get)(name=name)
    except OpenVpnServer.DoesNotExist as exc:
        raise VpnServiceError(f"Неизвестный сервер: {name}") from exc


async def _build_service(server_name: str) -> VpnService:
    server_obj = await _get_server(server_name)
    return VpnService(server=server_obj)


async def _servers_list_text() -> str:
    return await db_sync(
        lambda: ", ".join(OpenVpnServer.objects.values_list("name", flat=True)) or "нет"
    )()


async def _ensure_allowed(update: Update) -> bool:
    if _is_chat_allowed(update):
        return True
    if update.effective_chat:
        await update.effective_chat.send_message("Чат не авторизован для управления")
    return False


def _main_menu_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Мои подписки", callback_data="menu:subs")],
            [InlineKeyboardButton("Новая подписка", callback_data="menu:new")],
        ]
    )


async def show_main_menu(update: Update, text: str = "Главное меню"):
    query = update.callback_query
    if query:
        await query.answer()
        await query.edit_message_text(text=text, reply_markup=_main_menu_markup())
    else:
        await update.message.reply_text(text, reply_markup=_main_menu_markup())


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _ensure_allowed(update):
        return
    await _get_or_create_tg_user(update)
    welcome = (
        "Это бот для управления VPN-подписками. Здесь можно оформить подписку, оплатить и получить конфиг OpenVPN."
    )
    await show_main_menu(update, text=welcome + "\n\nВыберите действие:")


async def menu_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start(update, context)


async def list_subscriptions(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _ensure_allowed(update):
        return
    query = update.callback_query
    if query:
        await query.answer()

    tg_user = await _get_or_create_tg_user(update)
    subs = await db_sync(
        lambda: list(
            OpenVpnUser.objects.filter(telegram_user=tg_user)
            .select_related("server")
            .order_by("-created_at")
        )
    )()
    if not subs:
        text = "У вас пока нет подписок. Нажмите ‘Новая подписка’, чтобы оформить."
        markup = InlineKeyboardMarkup(
            [[InlineKeyboardButton("Новая подписка", callback_data="menu:new")],
             [InlineKeyboardButton("Назад", callback_data="menu:main")]]
        )
        if query:
            await query.edit_message_text(text=text, reply_markup=markup)
        else:
            await update.message.reply_text(text, reply_markup=markup)
        return

    buttons = [
        [InlineKeyboardButton(f"{sub.server.name}:{sub.client_name} ({sub.get_status_display()})", callback_data=f"sub:{sub.id}")]
        for sub in subs
    ]
    buttons.append([InlineKeyboardButton("Назад", callback_data="menu:main")])
    text_lines = ["Мои подписки:"] + [
        f"• {sub.server.name}:{sub.client_name} — {sub.get_status_display()} ({'оплачено' if sub.paid else 'не оплачено'})"
        for sub in subs
    ]
    text = "\n".join(text_lines)
    markup = InlineKeyboardMarkup(buttons)
    if query:
        await query.edit_message_text(text=text, reply_markup=markup)
    else:
        await update.message.reply_text(text, reply_markup=markup)


def _subscription_detail_text(sub: OpenVpnUser) -> str:
    return (
        f"Сервер: {sub.server.name}\n"
        f"Клиент: {sub.client_name}\n"
        f"Статус: {sub.get_status_display()}\n"
        f"Оплата: {'да' if sub.paid else 'нет'}\n"
        f"Создано: {sub.created_at:%Y-%m-%d %H:%M UTC}"
    )


async def subscription_detail(update: Update, context: ContextTypes.DEFAULT_TYPE, sub_id: int):
    if not await _ensure_allowed(update):
        return
    query = update.callback_query
    if query:
        await query.answer()
    try:
        sub = await db_sync(lambda: OpenVpnUser.objects.select_related("server").get(id=sub_id))()
    except OpenVpnUser.DoesNotExist:
        await (query or update.message).edit_message_text("Подписка не найдена")
        return

    buttons = []
    if sub.status == SubscriptionStatus.PENDING_PAYMENT:
        buttons.append([InlineKeyboardButton("Оплатить (мок)", callback_data=f"pay:{sub.id}")])
    if sub.status != SubscriptionStatus.REVOKED:
        buttons.append([InlineKeyboardButton("Получить конфиг", callback_data=f"cfg:{sub.id}")])
        buttons.append([InlineKeyboardButton("Отозвать", callback_data=f"revoke:{sub.id}")])
    buttons.append([InlineKeyboardButton("Назад", callback_data="menu:subs")])
    markup = InlineKeyboardMarkup(buttons)
    await query.edit_message_text(text=_subscription_detail_text(sub), reply_markup=markup)


async def _send_config(update: Update, sub: OpenVpnUser, config_text: str):
    bio = BytesIO(config_text.encode("utf-8"))
    bio.name = f"{sub.client_name}.ovpn"
    target = update.callback_query.message if update.callback_query else update.message
    await target.reply_document(InputFile(bio), caption=f"{sub.server.name}:{sub.client_name}")
    await target.reply_text(INSTRUCTIONS_TEXT)


async def pay_mock(update: Update, context: ContextTypes.DEFAULT_TYPE, sub_id: int):
    if not await _ensure_allowed(update):
        return
    query = update.callback_query
    if query:
        await query.answer()
    try:
        sub = await db_sync(lambda: OpenVpnUser.objects.select_related("server").get(id=sub_id))()
    except OpenVpnUser.DoesNotExist:
        await (query or update.message).edit_message_text("Подписка не найдена")
        return

    payment, _ = await db_sync(Payment.objects.get_or_create)(
        subscription=sub,
        status=PaymentStatus.PENDING,
        defaults={"provider": "mock", "amount": 0},
    )

    payment.status = PaymentStatus.PAID
    await db_sync(payment.save)(update_fields=["status", "updated_at"])
    sub.paid = True
    sub.status = SubscriptionStatus.PENDING_PAYMENT
    await db_sync(sub.save)(update_fields=["paid", "status", "updated_at"])

    await query.edit_message_text("Оплата прошла. Подписка активируется, пришлём конфиг автоматически.")


async def send_config(update: Update, context: ContextTypes.DEFAULT_TYPE, sub_id: int):
    if not await _ensure_allowed(update):
        return
    query = update.callback_query
    if query:
        await query.answer()
    try:
        sub = await db_sync(lambda: OpenVpnUser.objects.select_related("server").get(id=sub_id))()
    except OpenVpnUser.DoesNotExist:
        await (query or update.message).edit_message_text("Подписка не найдена")
        return

    config_text = sub.ovpn_config
    if not config_text and sub.status == SubscriptionStatus.ACTIVE:
        try:
            service = await _build_service(sub.server.name)
            config_text = service.get_client(sub.client_name)
            sub.ovpn_config = config_text
            await db_sync(sub.save)(update_fields=["ovpn_config", "updated_at"])
        except (VpnServiceError, requests.RequestException) as e:
            logger.exception("Не удалось получить конфиг", exc_info=e)
            await (query or update.message).reply_text(f"Ошибка: {e}")
            return

    if not config_text:
        target = query.message if query else update.message
        await target.reply_text("Конфиг пока не готов — требуется оплата или активация.")
        return

    await _send_config(update, sub, config_text)


async def revoke_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE, sub_id: int):
    if not await _ensure_allowed(update):
        return
    query = update.callback_query
    if query:
        await query.answer()
    try:
        sub = await db_sync(lambda: OpenVpnUser.objects.select_related("server").get(id=sub_id))()
    except OpenVpnUser.DoesNotExist:
        await (query or update.message).edit_message_text("Подписка не найдена")
        return

    try:
        service = await _build_service(sub.server.name)
        status = service.revoke_client(sub.client_name)
    except (VpnServiceError, requests.RequestException) as e:
        logger.exception("Не удалось отозвать", exc_info=e)
        await (query or update.message).reply_text(f"Ошибка: {e}")
        return

    sub.status = SubscriptionStatus.REVOKED
    sub.ovpn_config = ""
    sub.paid = False
    sub.executed = False
    await db_sync(sub.save)(update_fields=["status", "ovpn_config", "paid", "executed", "updated_at"])
    await (query or update.message).reply_text(f"Подписка отозвана ({status}).")
    await list_subscriptions(update, context)


def _parse_args(context: ContextTypes.DEFAULT_TYPE, expected: int):
    if len(context.args) != expected:
        return None
    return context.args


async def new_subscription(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _ensure_allowed(update):
        return
    args = _parse_args(context, 2)
    if not args:
        servers = await _servers_list_text()
        await update.message.reply_text(
            "Использование: /new <server> <nickname>\n"
            f"Доступные серверы: {servers}"
        )
        return

    server_name, nickname = args
    await _handle_subscription_creation(update, server_name, nickname)


async def new_subscription_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _ensure_allowed(update):
        return
    query = update.callback_query
    if query:
        await query.answer()
    tg_user = await _get_or_create_tg_user(update)
    servers = await _get_servers_list()
    if not servers:
        text = "Пока нет доступных серверов. Попробуйте позже."
        if query:
            await query.edit_message_text(text, reply_markup=_main_menu_markup())
        else:
            await update.message.reply_text(text, reply_markup=_main_menu_markup())
        return

    await _update_state(tg_user, {NEW_SUB_STATE_KEY: {"step": "nick"}})
    text = (
        "Оформление новой подписки. Шаг 1/2:\n"
        "Введите уникальный ник (до 64 символов, без пробелов/слэшей)."
    )
    if query:
        try:
            await query.edit_message_text(text, reply_markup=_main_menu_markup())
        except BadRequest as e:
            if "Message is not modified" not in str(e):
                raise
    else:
        await update.message.reply_text(text, reply_markup=_main_menu_markup())


async def _send_payment_prompt(update: Update, sub: OpenVpnUser):
    keyboard = InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Оплатить (мок)", callback_data=f"pay:{sub.id}")],
            [InlineKeyboardButton("К подпискам", callback_data="menu:subs")],
        ]
    )
    text = "Подписка создана и ожидает оплаты. Нажмите ‘Оплатить (мок)’ чтобы активировать."
    target = update.callback_query
    if target:
        try:
            await target.edit_message_text(text, reply_markup=keyboard)
        except BadRequest as e:
            if "Message is not modified" not in str(e):
                raise
    else:
        await update.message.reply_text(text, reply_markup=keyboard)


async def _create_or_update_subscription(tg_user: TelegramUser, server: OpenVpnServer, nickname: str):
    sub, created = await db_sync(OpenVpnUser.objects.get_or_create)(
        profile_nickname=nickname,
        defaults={
            "telegram_user": tg_user,
            "server": server,
            "client_name": nickname,
            "status": SubscriptionStatus.PENDING_PAYMENT,
            "paid": False,
            "executed": False,
        },
    )
    if not created and sub.status != SubscriptionStatus.REVOKED:
        return None, False
    if not created and sub.status == SubscriptionStatus.REVOKED:
        sub.status = SubscriptionStatus.PENDING_PAYMENT
        sub.telegram_user = tg_user
        sub.server = server
        sub.client_name = nickname
        sub.ovpn_config = ""
        sub.paid = False
        sub.executed = False
        await db_sync(sub.save)(
            update_fields=["status", "telegram_user", "server", "client_name", "ovpn_config", "paid", "executed", "updated_at"]
        )
    await db_sync(Payment.objects.get_or_create)(
        subscription=sub,
        status=PaymentStatus.PENDING,
        defaults={"provider": "mock", "amount": 0},
    )
    return sub, True


async def _handle_subscription_creation(update: Update, server_name: str, nickname: str):
    if not _validate_client_name(nickname):
        await _reply(update, "Имя должно быть до 64 символов без пробелов/слэшей")
        return

    tg_user = await _get_or_create_tg_user(update)
    try:
        server = await _get_server(server_name)
    except VpnServiceError as e:
        await _reply(update, str(e))
        return

    exists_active = await db_sync(
        lambda: OpenVpnUser.objects.filter(profile_nickname=nickname).exclude(status=SubscriptionStatus.REVOKED).exists()
    )()
    if exists_active:
        await _reply(update, "Такая подписка уже существует. Откройте её в меню.")
        return

    sub, _ = await _create_or_update_subscription(tg_user, server, nickname)
    await _clear_new_state(tg_user)
    await _send_payment_prompt(update, sub)


async def new_subscription_flow(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _ensure_allowed(update):
        return
    tg_user = await _get_or_create_tg_user(update)
    state = tg_user.state or {}
    sub_state = state.get(NEW_SUB_STATE_KEY)
    if not sub_state:
        return

    step = sub_state.get("step")
    text = (update.message.text or "").strip()

    if step == "nick":
        if not _validate_client_name(text):
            await update.message.reply_text("Ник должен быть до 64 символов без пробелов/слэшей. Попробуйте снова.")
            return
        taken = await db_sync(OpenVpnUser.objects.filter(profile_nickname=text).exists)()
        if taken:
            await update.message.reply_text("Такой ник уже занят, выберите другой")
            return
        servers = await _get_servers_list()
        if not servers:
            await update.message.reply_text("Пока нет доступных серверов. Попробуйте позже.")
            await _clear_new_state(tg_user)
            return
        state[NEW_SUB_STATE_KEY] = {"step": "server", "nickname": text}
        await _update_state(tg_user, state)
        buttons = [[InlineKeyboardButton(name, callback_data=f"pickserver:{name}")] for name in servers]
        buttons.append([InlineKeyboardButton("Отмена", callback_data="menu:main")])
        await update.message.reply_text("Шаг 2/2: выберите сервер", reply_markup=InlineKeyboardMarkup(buttons))
        return

    # other steps: ignore or prompt restart


async def pick_server_for_new(update: Update, context: ContextTypes.DEFAULT_TYPE, server_name: str):
    if not await _ensure_allowed(update):
        return
    query = update.callback_query
    if query:
        await query.answer()
    tg_user = await _get_or_create_tg_user(update)
    state = tg_user.state or {}
    sub_state = state.get(NEW_SUB_STATE_KEY)
    if not sub_state or "nickname" not in sub_state:
        await (query or update.message).reply_text("Сначала введите ник через ‘Новая подписка’.")
        return

    nickname = sub_state["nickname"]
    await _handle_subscription_creation(update, server_name, nickname)


def build_application() -> Application:
    _require_config()
    application = Application.builder().token(settings.TELEGRAM_BOT_TOKEN).build()
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", menu_handler))
    application.add_handler(CommandHandler("menu", menu_handler))
    application.add_handler(CommandHandler("new", new_subscription))

    application.add_handler(CallbackQueryHandler(lambda u, c: start(u, c), pattern="^menu:main$"))
    application.add_handler(CallbackQueryHandler(list_subscriptions, pattern="^menu:subs$"))
    application.add_handler(CallbackQueryHandler(new_subscription_prompt, pattern="^menu:new$"))
    application.add_handler(
        CallbackQueryHandler(
            lambda u, c: subscription_detail(u, c, int(u.callback_query.data.split(":")[1])),
            pattern="^sub:",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            lambda u, c: pay_mock(u, c, int(u.callback_query.data.split(":")[1])),
            pattern="^pay:",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            lambda u, c: send_config(u, c, int(u.callback_query.data.split(":")[1])),
            pattern="^cfg:",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            lambda u, c: revoke_subscription(u, c, int(u.callback_query.data.split(":")[1])),
            pattern="^revoke:",
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            lambda u, c: pick_server_for_new(u, c, u.callback_query.data.split(":")[1]),
            pattern="^pickserver:",
        )
    )
    application.add_handler(MessageHandler(filters.TEXT & (~filters.COMMAND), new_subscription_flow))
    return application
