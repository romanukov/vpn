from unittest.mock import MagicMock, patch

from django.test import TestCase

from vpn.models import OpenVpnServer
from vpn.vpn import VpnService, VpnServiceError


def _resp(status_code=200, text="ok", json_data=None):
    mock = MagicMock()
    mock.status_code = status_code
    mock.text = text
    if json_data is not None:
        mock.json.return_value = json_data
    else:
        mock.json.side_effect = ValueError("no json")
    return mock


class VpnServiceTests(TestCase):
    def setUp(self):
        self.server = OpenVpnServer.objects.create(
            name="fra",
            base_url="https://vpn.example.com/",
            api_key="secret",
        )
        self.service = VpnService(server=self.server, timeout=5)

    @patch("vpn.vpn.requests.request")
    def test_create_client_success(self, request_mock):
        responses = [
            _resp(200, text="{\"status\": \"ok\"}"),
            _resp(200, text="config-text"),
        ]
        responses[1].headers = {}
        request_mock.side_effect = responses

        actual_name, cfg = self.service.create_client("alice")

        self.assertEqual(actual_name, "alice")
        self.assertEqual(cfg, "config-text")
        self.assertEqual(request_mock.call_count, 2)

        # Healthcheck call
        method, url = request_mock.call_args_list[0][0][0:2]
        headers = request_mock.call_args_list[0][1]["headers"]
        self.assertEqual(method, "get")
        self.assertEqual(url, "https://vpn.example.com/health")
        self.assertEqual(headers["X-Api-Key"], "secret")

        # Create call
        method2, url2 = request_mock.call_args_list[1][0][0:2]
        kwargs = request_mock.call_args_list[1][1]
        self.assertEqual(method2, "post")
        self.assertEqual(url2, "https://vpn.example.com/clients")
        self.assertEqual(kwargs["json"], {"name": "alice"})
        self.assertEqual(kwargs["headers"]["Content-Type"], "application/json")

    @patch("vpn.vpn.requests.request")
    def test_create_client_conflict_raises(self, request_mock):
        request_mock.side_effect = [
            _resp(200, text="{\"status\": \"ok\"}"),
            _resp(409, text="conflict"),
        ]

        with self.assertRaises(VpnServiceError) as ctx:
            self.service.create_client("alice")
        self.assertIn("клиент уже существует", str(ctx.exception))

    @patch("vpn.vpn.requests.request")
    def test_revoke_client_sets_revoked_status(self, request_mock):
        request_mock.side_effect = [
            _resp(200, text="{\"status\": \"ok\"}"),
            _resp(200, json_data={"status": "revoked"}),
        ]

        status = self.service.revoke_client("alice")
        self.assertEqual(status, "revoked")
        self.assertEqual(request_mock.call_count, 2)

    @patch("vpn.vpn.requests.request")
    def test_health_check_failure(self, request_mock):
        request_mock.side_effect = [
            _resp(500, text="fail"),  # health
            _resp(500, text="fail"),  # actual request
        ]

        with self.assertRaises(VpnServiceError) as ctx:
            self.service.get_client("alice")
        self.assertIn("ошибка 500", str(ctx.exception))
        self.assertEqual(request_mock.call_count, 2)
