#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Falcon OpenVPN API (sync, gevent-friendly)
-----------------------------------------
REST API поверх angristan/openvpn-install.sh

Требования:
    pip install falcon gevent

Запуск:
    python3 api.py
или:
    gunicorn -k gevent api:app -b 0.0.0.0:8000

Эндпоинты:
    POST   /clients          body: {"name": "user1"} -> создаёт .ovpn и возвращает текст
    GET    /clients/{name}   -> возвращает .ovpn
    DELETE /clients/{name}   -> отзывает + удаляет .ovpn
    GET    /health
"""

import os
import hmac
import logging
import random
import subprocess
import threading
from pathlib import Path

import falcon
from falcon import Request, Response
from dotenv import load_dotenv

# -------------------------
# Конфигурация
# -------------------------

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")
SCRIPT_PATH = BASE_DIR / "openvpn-install.sh"

CLIENT_CONFIG_DIR = Path(os.environ.get("OVPN_CLIENT_DIR", str(Path.home()))).expanduser()
EASYRSA_DIR = Path(os.environ.get("EASYRSA_DIR", "/etc/openvpn/server/easy-rsa")).expanduser()
CRL_PATH = Path(os.environ.get("CRL_PATH", "/etc/openvpn/server/crl.pem")).expanduser()
API_KEY = os.environ.get("MANAGEMENT_API_KEY")

if not API_KEY:
    raise RuntimeError("MANAGEMENT_API_KEY не задан — API должно быть защищено ключом")

# lock для синхронного вызова shell-скрипта
script_lock = threading.Lock()
logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


# -------------------------
# Утилиты
# -------------------------

def ensure_script_exists():
    if not SCRIPT_PATH.exists():
        msg = f"openvpn-install.sh не найден по пути: {SCRIPT_PATH}"
        logger.error(msg)
        raise RuntimeError(msg)


def validate_client_name(name: str):
    if not name or len(name) > 64:
        raise falcon.HTTPBadRequest(description="Некорректное имя клиента")
    forbidden = set("/\\ \t\n\r")
    if any(ch in forbidden for ch in name):
        raise falcon.HTTPBadRequest(description="Имя клиента содержит недопустимые символы")


def get_client_config_path(name: str) -> Path:
    return CLIENT_CONFIG_DIR / f"{name}.ovpn"


def run_openvpn_install(env: dict, inputs: list[str] | None = None) -> dict:
    """
    Запускает openvpn-install.sh с нужными переменными.
    MENU_OPTION/CLIENT/PASS управляют действием.
    """
    ensure_script_exists()

    env_full = os.environ.copy()
    env_full.update(env)
    env_full.setdefault("AUTO_INSTALL", "y")

    input_str = None
    if inputs:
        lines = list(inputs)
        if lines and lines[-1] != "":
            lines.append("")
        input_str = "\n".join(lines)

    with script_lock:
        try:
            proc = subprocess.run(
                [str(SCRIPT_PATH)],
                cwd=str(BASE_DIR),
                env=env_full,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                input=input_str,
                timeout=int(os.environ.get("OVPN_SCRIPT_TIMEOUT", "120")),
            )
        except subprocess.TimeoutExpired as e:
            msg = f"openvpn-install.sh завис (timeout {e.timeout}s) с окружением {env}"
            logger.error(msg)
            raise RuntimeError(msg)

    result = {"returncode": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}

    logger.info(
        "[script] rc=%s len(stdout)=%s len(stderr)=%s",
        proc.returncode,
        len(proc.stdout or ""),
        len(proc.stderr or ""),
    )
    if proc.stdout:
        logger.info("[script stdout]\\n%s", proc.stdout)
    if proc.stderr:
        logger.info("[script stderr]\\n%s", proc.stderr)

    if proc.returncode != 0:
        msg = (
            f"openvpn-install.sh завершился с кодом {proc.returncode}\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
        logger.error(msg)
        raise RuntimeError(msg)

    return result


def log_uncaught(ex, req, resp, params):
    logger.exception("Unhandled error: %s", ex)
    raise ex


def cleanup_easyrsa_client(name: str):
    """
    Удаляет артефакты клиента из easy-rsa и генерирует CRL.

    NB: предполагается классический путь /etc/openvpn/server/easy-rsa, можно переопределить EASYRSA_DIR/CRL_PATH.
    """
    req = EASYRSA_DIR / "pki" / "reqs" / f"{name}.req"
    key = EASYRSA_DIR / "pki" / "private" / f"{name}.key"
    crt = EASYRSA_DIR / "pki" / "issued" / f"{name}.crt"
    revoked = EASYRSA_DIR / "pki" / "revoked" / f"{name}.crt"
    index = EASYRSA_DIR / "pki" / "index.txt"

    for path in (req, key, crt, revoked):
        try:
            if path.exists():
                path.unlink()
                logger.info("[cleanup] removed %s", path)
        except Exception as e:
            logger.warning("[cleanup] failed to remove %s: %s", path, e)

    try:
        if index.exists():
            lines = index.read_text(encoding="utf-8").splitlines()
            filtered = [ln for ln in lines if name not in ln]
            index.write_text("\n".join(filtered) + ("\n" if filtered else ""), encoding="utf-8")
            logger.info("[cleanup] pruned index.txt entries for %s", name)
    except Exception as e:
        logger.warning("[cleanup] failed to prune index.txt: %s", e)

    # regenerate CRL
    easyrsa_bin = EASYRSA_DIR / "easyrsa"
    if easyrsa_bin.exists():
        try:
            proc = subprocess.run(
                [str(easyrsa_bin), "--batch", "gen-crl"],
                cwd=str(EASYRSA_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=int(os.environ.get("EASYRSA_GEN_CRL_TIMEOUT", "60")),
            )
            logger.info("[cleanup] gen-crl rc=%s stdout_len=%s stderr_len=%s", proc.returncode, len(proc.stdout or ""), len(proc.stderr or ""))
            if proc.returncode != 0:
                logger.error("[cleanup] gen-crl failed: %s\n%s", proc.stdout, proc.stderr)
            else:
                crl_src = EASYRSA_DIR / "pki" / "crl.pem"
                if crl_src.exists():
                    try:
                        CRL_PATH.parent.mkdir(parents=True, exist_ok=True)
                        crl_path_tmp = CRL_PATH
                        crl_path_tmp.write_bytes(crl_src.read_bytes())
                        crl_path_tmp.chmod(0o644)
                        logger.info("[cleanup] crl.pem updated at %s", CRL_PATH)
                    except Exception as e:
                        logger.warning("[cleanup] failed to copy crl.pem: %s", e)
        except subprocess.TimeoutExpired as e:
            logger.error("[cleanup] gen-crl timeout %ss: %s", e.timeout, e)


# -------------------------
# Ресурсы API
# -------------------------

class HealthResource:
    def on_get(self, req: Request, resp: Response):
        resp.media = {"status": "ok"}


class AuthMiddleware:
    def process_request(self, req: Request, resp: Response):
        provided_key = req.get_header("X-Api-Key")
        if not provided_key:
            raise falcon.HTTPUnauthorized(description="Нужен заголовок X-Api-Key")

        if not hmac.compare_digest(provided_key, API_KEY):
            raise falcon.HTTPUnauthorized(description="Неверный ключ")


class ClientCollectionResource:
    """POST /clients — создать клиента и вернуть его конфиг"""

    def on_post(self, req: Request, resp: Response):
        try:
            body = req.media
        except Exception:
            raise falcon.HTTPBadRequest(description="Нужно передать JSON")

        if not body or "name" not in body:
            raise falcon.HTTPBadRequest(description="'name' обязателен")

        base_name = body["name"]
        validate_client_name(base_name)
        logger.info("[create] requested name=%s", base_name)

        def is_conflict(stdout: str) -> bool:
            text = (stdout or "").lower()
            return "already" in text and ("client" in text or "cn" in text)

        attempts = 0
        last_result = None
        while attempts < 5:
            name = base_name if attempts == 0 else f"{base_name}_{random.randint(0, 99999999):08d}"
            cfg_path = get_client_config_path(name)

            # если файл уже есть — попробуем следующий суффикс
            if cfg_path.exists():
                attempts += 1
                continue

            try:
                result = run_openvpn_install(
                    {
                        "MENU_OPTION": "1",  # add client
                        "CLIENT": name,
                        "PASS": "1",  # без пароля
                    },
                    inputs=["1", name, "1"],
                )
                last_result = result
            except RuntimeError as e:
                logger.exception("[create] script error for %s", name)
                raise falcon.HTTPInternalServerError(title="Script error", description=str(e))

            if is_conflict(result.get("stdout", "")):
                logger.info("[create] %s conflict in easy-rsa, retry with suffix", name)
                attempts += 1
                continue

            if not cfg_path.exists():
                logger.error(
                    "[create] config not found for %s, expected at %s (script result: %s)",
                    name,
                    cfg_path,
                    result,
                )
                raise falcon.HTTPInternalServerError(
                    title="Config not found",
                    description=f".ovpn файл не появился по пути {cfg_path}"
                )

            try:
                config_text = cfg_path.read_text(encoding="utf-8")
            except Exception as e:
                raise falcon.HTTPInternalServerError(title="Read error", description=f"Не удалось прочитать .ovpn: {e}")

            resp.content_type = "text/plain; charset=utf-8"
            resp.text = config_text
            resp.set_header("X-Client-Name", name)
            return

        raise falcon.HTTPInternalServerError(
            title="Create failed",
            description=f"Не удалось создать клиента после {attempts} попыток; последний результат: {last_result}"
        )


class ClientItemResource:
    """GET /clients/{name} → вернуть конфиг
       DELETE /clients/{name} → отозвать
    """

    def on_get(self, req: Request, resp: Response, name: str):
        validate_client_name(name)
        cfg_path = get_client_config_path(name)

        if not cfg_path.exists():
            raise falcon.HTTPNotFound()

        try:
            config_text = cfg_path.read_text(encoding="utf-8")
        except Exception as e:
            raise falcon.HTTPInternalServerError(title="Read error", description=str(e))

        resp.content_type = "text/plain; charset=utf-8"
        resp.text = config_text

    def on_delete(self, req: Request, resp: Response, name: str):
        validate_client_name(name)

        try:
            result = run_openvpn_install(
                {
                    "MENU_OPTION": "2",  # remove client
                    "CLIENT": name,
                }
            )
        except RuntimeError as e:
            raise falcon.HTTPInternalServerError(title="Script error", description=str(e))

        cfg_path = get_client_config_path(name)
        try:
            if cfg_path.exists():
                cfg_path.unlink()
        except Exception:
            pass  # not fatal

        resp.media = {"status": "revoked", "name": name}


# -------------------------
# Falcon app
# -------------------------

app = falcon.App(middleware=[AuthMiddleware()])
app.add_error_handler(Exception, log_uncaught)

app.add_route("/health", HealthResource())
app.add_route("/clients", ClientCollectionResource())
app.add_route("/clients/{name}", ClientItemResource())


# -------------------------
# Локальный запуск
# -------------------------

if __name__ == "__main__":
    #
    # gevent WSGI server
    #
    from gevent import pywsgi

    port = int(os.environ.get("PORT", "8000"))
    print(f"[+] Starting server on :{port} (gevent WSGI)")
    server = pywsgi.WSGIServer(("0.0.0.0", port), app)
    server.serve_forever()
