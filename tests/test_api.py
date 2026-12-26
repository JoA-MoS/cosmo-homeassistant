import asyncio
from datetime import UTC
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from custom_components.cosmo.api import CosmoApiError, CosmoAuthError, CosmoClient
from custom_components.cosmo.const import EP_MAP, EP_TOKEN, EP_TOKEN_REFRESH


class Response:
    def __init__(self, status=200, body=None):
        self.status = status
        self.content_length: int | None = None
        self.body = body if body is not None else {}

    async def text(self):
        return str(self.body)

    async def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body

    async def __aenter__(self):
        await asyncio.sleep(0)  # exercise concurrent token recovery
        return self

    async def __aexit__(self, *args):
        return False


def make_client(responses):
    session = MagicMock()
    session.request.side_effect = responses
    client = CosmoClient(session, "parent@example.test", "private-password")
    client._access = "old-token"
    client._refresh = "old-refresh"
    return client, session


def tokens():
    return Response(
        body={
            "data": {
                "accessToken": "new-token",
                "refreshToken": "new-refresh",
                "expDate": "2099-01-01T00:00:00Z",
            }
        }
    )


@pytest.mark.parametrize(
    "expired",
    [Response(401), Response(403), Response(body={"status": 2, "message": "SECRET"})],
)
async def test_auth_failure_recovers_once(expired):
    client, session = make_client(
        [expired, tokens(), Response(body={"data": {"Devices": []}})]
    )
    assert await client.get_devices() == []
    assert [c.args[1] for c in session.request.call_args_list] == [
        EP_MAP,
        EP_TOKEN_REFRESH,
        EP_MAP,
    ]
    assert all(c.kwargs["timeout"].total == 30 for c in session.request.call_args_list)


async def test_persistent_auth_failure_is_bounded():
    client, session = make_client([Response(401), tokens(), Response(403)])
    with pytest.raises(CosmoAuthError):
        await client.get_devices()
    assert session.request.call_count == 3


async def test_refresh_failure_falls_back_to_single_login():
    client, session = make_client(
        [
            Response(401),
            Response(401),
            tokens(),
            Response(body={"data": {"Devices": []}}),
        ]
    )
    assert await client.get_devices() == []
    assert [c.args[1] for c in session.request.call_args_list] == [
        EP_MAP,
        EP_TOKEN_REFRESH,
        EP_TOKEN,
        EP_MAP,
    ]


async def test_login_failure_never_recurses():
    client, session = make_client(
        [Response(body={"status": 2, "message": "private-password"})]
    )
    with pytest.raises(CosmoAuthError) as caught:
        await client.login()
    assert "private-password" not in str(caught.value)
    assert session.request.call_count == 1


@pytest.mark.parametrize(
    "failure",
    [
        Response(500, {"secret": "PRIVATE"}),
        Response(body=ValueError("PRIVATE")),
        TimeoutError("PRIVATE"),
        aiohttp.ClientConnectionError("PRIVATE"),
    ],
)
async def test_errors_sanitized_and_wrapped(failure):
    client, _session = make_client([failure])
    with pytest.raises(CosmoApiError) as caught:
        await client.get_devices()
    assert "PRIVATE" not in str(caught.value)


async def test_concurrent_expiry_only_refreshes_once():
    session = MagicMock()
    refreshes = 0

    def request(method, url, **kwargs):
        nonlocal refreshes
        if url == EP_TOKEN_REFRESH:
            refreshes += 1
            return tokens()
        if kwargs["headers"].get("Authorization") == "Bearer old-token":
            return Response(401)
        return Response(body={"data": {"Devices": []}})

    session.request.side_effect = request
    client = CosmoClient(session, "email", "password")
    client._access = "old-token"
    client._refresh = "refresh"
    assert await asyncio.gather(*(client.get_devices() for _ in range(4))) == [
        [],
        [],
        [],
        [],
    ]
    assert refreshes == 1


async def test_refresh_and_login_rejection_are_bounded():
    client, session = make_client(
        [Response(401), Response(403), Response(body={"status": 2})]
    )
    with pytest.raises(CosmoAuthError):
        await client.get_devices()
    assert [c.args[1] for c in session.request.call_args_list] == [
        EP_MAP,
        EP_TOKEN_REFRESH,
        EP_TOKEN,
    ]


async def test_expired_token_refresh_is_serialized():
    from datetime import datetime

    client, session = make_client(
        [tokens()] + [Response(body={"data": {"Devices": []}}) for _ in range(4)]
    )
    client._exp = datetime(2020, 1, 1, tzinfo=UTC)
    assert await asyncio.gather(*(client.get_devices() for _ in range(4))) == [
        [],
        [],
        [],
        [],
    ]
    assert [c.args[1] for c in session.request.call_args_list].count(
        EP_TOKEN_REFRESH
    ) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"data": None},
        {"data": {"Devices": "invalid"}},
        {"data": {"Devices": [None]}},
        {"data": {"Devices": [{}]}},
    ],
)
async def test_malformed_map_data_is_an_api_error(payload):
    client, _ = make_client([Response(body=payload)])
    with pytest.raises(CosmoApiError):
        await client.get_devices()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"data": None},
        {"data": {"accessToken": 1}},
        {"data": {"accessToken": "token", "expDate": "bad"}},
    ],
)
async def test_malformed_auth_is_a_sanitized_auth_error(payload):
    client, session = make_client([Response(body=payload)])
    with pytest.raises(CosmoAuthError):
        await client.login()
    assert session.request.call_count == 1


async def test_error_body_is_never_read():
    response = Response(500, {"token": "PRIVATE"})
    response.text = AsyncMock(side_effect=AssertionError("body must not be read"))
    response.json = AsyncMock(side_effect=AssertionError("body must not be read"))
    client, _ = make_client([response])
    with pytest.raises(CosmoApiError, match="HTTP 500"):
        await client.get_devices()
    response.text.assert_not_awaited()
    response.json.assert_not_awaited()


async def test_no_token_initial_login_and_device_selection():
    client, session = make_client(
        [tokens(), Response(body={"data": {"Devices": [{"id": 99}, {"id": 42}]}})]
    )
    client._access = None
    assert await client.get_device("42") == {"id": 42}
    assert session.request.call_args_list[0].args[1] == EP_TOKEN


async def test_active_tracking_command_payload_and_empty_success():
    client, session = make_client([Response(204)])
    await client.set_active_tracking("42", True, 300, 10)
    call = session.request.call_args
    assert call.args == ("PUT", "https://api.myfilip.com/v2/settings/42")
    assert call.kwargs["json"] == {
        "activeTrackingEnable": True,
        "activeTrackingDuration": 300,
        "activeTrackingFrequency": 10,
    }


async def test_empty_http_200_command_is_supported():
    response = Response(200, ValueError("empty body"))
    response.content_length = 0
    client, _ = make_client([response])
    await client.set_active_tracking("42", True, 300, 10)


async def test_empty_device_list_is_supported():
    client, _ = make_client([Response(body={"data": {"Devices": None}})])
    assert await client.get_devices() == []


async def test_expired_access_without_refresh_logs_in_once():
    client, session = make_client(
        [Response(401), tokens(), Response(body={"data": {"Devices": []}})]
    )
    client._refresh = None
    assert await client.get_devices() == []
    assert [call.args[1] for call in session.request.call_args_list] == [
        EP_MAP,
        EP_TOKEN,
        EP_MAP,
    ]
