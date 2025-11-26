import logging
from dataclasses import dataclass

import requests

from .models import OpenVpnServer

logger = logging.getLogger(__name__)


class VpnServiceError(Exception):
    pass


@dataclass
class VpnService:
    server: OpenVpnServer
    timeout: int = 15

    def _headers(self):
        return {"X-Api-Key": self.server.api_key}

    def _request(self, method: str, path: str, json_body=None):
        url = f"{self.server.base_url.rstrip('/')}{path}"
        headers = self._headers()
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        resp = requests.request(method, url, json=json_body, headers=headers, timeout=self.timeout)
        return resp

    def _check_health(self):
        resp = self._request("get", "/health")
        if resp.status_code != 200:
            raise VpnServiceError(
                f"{self.server.name}: healthcheck {resp.status_code}: {resp.text} ({self.server.base_url})"
            )

    def _try_health(self):
        try:
            self._check_health()
        except VpnServiceError as e:
            logger.warning("Healthcheck failed, continue anyway: %s", e)

    def create_client(self, name: str) -> tuple[str, str]:
        self._try_health()
        resp = self._request("post", "/clients", json_body={"name": name})
        if resp.status_code == 409:
            raise VpnServiceError(f"{self.server.name}: клиент уже существует")
        if resp.status_code != 200:
            raise VpnServiceError(
                f"{self.server.name}: ошибка {resp.status_code}: {resp.text} ({self.server.base_url})"
            )
        actual_name = resp.headers.get("X-Client-Name", name)
        return actual_name, resp.text

    def get_client(self, name: str) -> str:
        self._try_health()
        resp = self._request("get", f"/clients/{name}")
        if resp.status_code == 404:
            raise VpnServiceError(f"{self.server.name}: клиента {name} нет")
        if resp.status_code != 200:
            raise VpnServiceError(
                f"{self.server.name}: ошибка {resp.status_code}: {resp.text} ({self.server.base_url})"
            )
        return resp.text

    def revoke_client(self, name: str) -> str:
        self._try_health()
        resp = self._request("delete", f"/clients/{name}")
        if resp.status_code == 404:
            raise VpnServiceError(f"{self.server.name}: клиента {name} нет")
        if resp.status_code != 200:
            raise VpnServiceError(
                f"{self.server.name}: ошибка {resp.status_code}: {resp.text} ({self.server.base_url})"
            )
        try:
            return resp.json().get("status", "revoked")
        except Exception:
            return "revoked"
