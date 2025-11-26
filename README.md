# OpenVPN Management API

Небольшая Falcon‑апишка для управления коммерческим OpenVPN, развернутым через `angristan/openvpn-install.sh`. Запускается на том же сервере, что и VPN, и даёт минимальный REST-интерфейс для создания, получения и отзыва клиентских конфигов.

## Требования
- Python 3.8+ (скрипт проверен с 3.10+)
- Доступен `openvpn-install.sh` из репозитория angristan (лежит рядом с `management_api.py`)
- Пакеты Python: `falcon`, `gevent`
- Переменные окружения: `MANAGEMENT_API_KEY` (секрет для `X-Api-Key`)

Установка зависимостей:

```bash
pip install falcon gevent
```

Для серверного бота:

```bash
pip install -r requirements.txt
```

Секреты и конфиги держите в `.env` (см. `.env.example`):

```bash
cp .env.example .env
# отредактируйте значения ключей
```

## Настройка
- Положите `management_api.py` в директорию с `openvpn-install.sh` на VPN-сервере.
- По умолчанию .ovpn-файлы читаются из `$HOME`. Можно переопределить каталог через переменную окружения `OVPN_CLIENT_DIR` (например, `/etc/openvpn/clients`).
- Учтите, что скрипт запускает `openvpn-install.sh` в headless-режиме с нужными переменными (`MENU_OPTION`, `CLIENT`, `PASS`).
- Перед запуском задайте `MANAGEMENT_API_KEY` — без него API не стартует. Ограничивайте доступ через сеть/ACL/прокси.

### Telegram-бот (отдельный сервер)

- Django-приложение лежит в `botserver/`, запускается на выделенном сервере, который ходит в несколько VPN management-api.
- Переменные окружения:
  - `TELEGRAM_BOT_TOKEN` — токен бота
  - `TELEGRAM_ALLOWED_CHAT_IDS` — список разрешённых chat_id через запятую (пусто — разрешены все)
  - `DJANGO_SECRET_KEY`/`DJANGO_DEBUG`/`DJANGO_ALLOWED_HOSTS` — опционально для самого Django
- Серверы VPN заводятся в БД через модель `OpenVpnServer` (name, base_url, api_key). Можно создать через Django shell:

```bash
python botserver/manage.py shell
>>> from vpn.models import OpenVpnServer
>>> OpenVpnServer.objects.create(name="fra", base_url="https://vpn1.example.com", api_key="..."
... )
```
- Маршрут healthcheck бота: `/health/` (возвращает `{ "status": "ok" }`).
- Команда запуска polling:

```bash
python botserver/manage.py runbot
```

- UX бота:
  - `/start` выводит приветствие и главное меню с кнопками «Мои подписки» и «Новая подписка».
  - «Мои подписки» — список подписок пользователя, переход в детали (конфиг/отозвать/оплатить если нужно).
  - «Новая подписка» — подсказка по вводу `/new <server> <client_name>`; после создания подписка ждёт оплаты.
  - Оплата пока моковая: кнопка «Оплатить (мок)» создаёт клиента через management_api, меняет статус на active и присылает .ovpn + инструкцию по установке OpenVPN Connect.
  - Основные команды: `/start`, `/menu`, `/new <server> <client_name>`; остальное — через кнопки.

## Запуск
Локально (gevent WSGI):

```bash
PORT=8000 python3 management_api.py
```

Через gunicorn (перед продом заверните в systemd/pm2/докер):

```bash
gunicorn -k gevent management_api:app -b 0.0.0.0:8000
```

Проксируйте трафик через nginx/traefik/caddy и повесьте аутентификацию/ACL, иначе API будет открыто всем.

## Эндпоинты
- `GET  /health` — простой healthcheck (`{"status": "ok"}`).
- `POST /clients` — создать клиента. Body: `{"name": "user1"}`. Возвращает текст .ovpn.
- `GET  /clients/{name}` — вернуть .ovpn по имени.
- `DELETE /clients/{name}` — отозвать клиента и удалить его .ovpn, ответ `{"status": "revoked", "name": "user"}`.

Особенности:
- Имя клиента — до 64 символов, без пробелов/слэшей/табов/переносов. При конфликте (`409`) значит .ovpn уже есть.
- При ошибке shell-скрипта возвращается `500` с текстом stderr/stdout.

## Примеры
Создать клиента и сохранить конфиг:

```bash
curl -X POST http://127.0.0.1:8000/clients \
  -H 'Content-Type: application/json' \
  -H 'X-Api-Key: <MANAGEMENT_API_KEY>' \
  -d '{"name": "alice"}' > alice.ovpn
```

Получить конфиг повторно:

```bash
curl http://127.0.0.1:8000/clients/alice -H 'X-Api-Key: <MANAGEMENT_API_KEY>'
```

Отозвать:

```bash
curl -X DELETE http://127.0.0.1:8000/clients/alice -H 'X-Api-Key: <MANAGEMENT_API_KEY>'
```

Healthcheck для балансировщика:

```bash
curl http://127.0.0.1:8000/health -H 'X-Api-Key: <MANAGEMENT_API_KEY>'
```

## Деплой подсказки
- Запускайте под отдельным пользователем без логина; дайте права читать/писать каталог с .ovpn и исполнять `openvpn-install.sh`.
- Обновления OpenVPN/скрипта согласуйте с API: при изменении формата переменных в `openvpn-install.sh` может потребоваться правка `run_openvpn_install`.
- Логируйте доступ (nginx access log) и включайте rate-limit на эндпоинты создания/удаления.
