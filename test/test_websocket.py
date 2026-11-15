"""
WebSocket Tests
===============
Authentication, real-time fan-out between a user's devices, and revocation.
"""

import pytest
from starlette.websockets import WebSocketDisconnect

from test.conftest import API, bearer, get_auth_headers, login_user, register_user, save_item

WS = f"{API}/ws"


def _receive_until(ws, event: str, limit: int = 10) -> dict:
    """Read messages until one with the given event arrives; return its data."""
    for _ in range(limit):
        message = ws.receive_json()
        if message["event"] == event:
            return message["data"]
    raise AssertionError(f"did not receive a '{event}' event")


def _assert_closed_unauthorized(ws):
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_json()
    assert closed.value.code == 4001


class TestAuthentication:
    def test_connect_with_query_token(self, client):
        data = register_user(client)
        with client.websocket_connect(f"{WS}?token={data['token']}") as ws:
            connected = _receive_until(ws, "connected")
            assert connected["user_id"] == data["id"]
            assert _receive_until(ws, "device_count") == {"count": 1}

    def test_connect_with_authorization_header(self, client):
        data = register_user(client)
        with client.websocket_connect(WS, headers=bearer(data["token"])) as ws:
            assert _receive_until(ws, "connected")["user_id"] == data["id"]

    @pytest.mark.parametrize("url", [WS, f"{WS}?token=garbage", f"{WS}?token=a.b.c"])
    def test_invalid_or_missing_token_closes_with_4001(self, client, url):
        with client.websocket_connect(url) as ws:
            _assert_closed_unauthorized(ws)

    def test_refresh_token_is_not_accepted(self, client):
        data = register_user(client)
        with client.websocket_connect(f"{WS}?token={data['refresh_token']}") as ws:
            _assert_closed_unauthorized(ws)

    def test_logged_out_token_is_rejected(self, client):
        data = register_user(client)
        client.post(f"{API}/auth/logout", headers=bearer(data["token"]))
        with client.websocket_connect(f"{WS}?token={data['token']}") as ws:
            _assert_closed_unauthorized(ws)


class TestRealtimeSync:
    def test_item_saved_over_rest_is_pushed_to_connected_devices(self, client):
        data = register_user(client)
        with client.websocket_connect(f"{WS}?token={data['token']}") as ws:
            _receive_until(ws, "device_count")
            saved = save_item(client, bearer(data["token"]), "from the laptop", source_device_name="Laptop")

            pushed = _receive_until(ws, "clipboard_updated")
            assert pushed["id"] == saved["id"]
            assert pushed["content"] == "from the laptop"
            assert pushed["source_device_name"] == "Laptop"

    def test_delete_over_rest_is_pushed(self, client):
        data = register_user(client)
        headers = bearer(data["token"])
        item = save_item(client, headers)
        with client.websocket_connect(f"{WS}?token={data['token']}") as ws:
            _receive_until(ws, "device_count")
            client.delete(f"{API}/clipboard/personal/{item['id']}", headers=headers)
            assert _receive_until(ws, "clipboard_deleted") == {"id": item["id"]}

    def test_two_devices_of_one_user_see_each_other(self, client):
        register_user(client, "two@example.com", "TwoDev1234")
        phone = login_user(client, "two@example.com", "TwoDev1234")
        laptop = login_user(client, "two@example.com", "TwoDev1234")

        with client.websocket_connect(f"{WS}?token={phone['token']}") as phone_ws:
            assert _receive_until(phone_ws, "device_count") == {"count": 1}
            with client.websocket_connect(f"{WS}?token={laptop['token']}") as laptop_ws:
                assert _receive_until(phone_ws, "device_count") == {"count": 2}
                _receive_until(laptop_ws, "device_count")

                laptop_ws.send_json({"event": "clipboard_update", "data": {
                    "content": "typed on the laptop", "content_type": "text", "source_device_name": "Laptop",
                }})
                assert _receive_until(phone_ws, "clipboard_updated")["content"] == "typed on the laptop"
                assert _receive_until(laptop_ws, "clipboard_updated")["content"] == "typed on the laptop"

            # The laptop disconnected.
            assert _receive_until(phone_ws, "device_count") == {"count": 1}

    def test_events_never_cross_users(self, client):
        alice = register_user(client, "alice@example.com")
        bob = register_user(client, "bob@example.com")
        with client.websocket_connect(f"{WS}?token={bob['token']}") as bob_ws:
            _receive_until(bob_ws, "device_count")
            save_item(client, bearer(alice["token"]), "alice only")

            # Bob's next message is the answer to his own request, not Alice's item.
            bob_ws.send_json({"event": "sync_request", "data": {}})
            message = bob_ws.receive_json()
            assert message["event"] == "sync_response"
            assert message["data"]["items"] == []

    def test_rest_and_websocket_save_of_the_same_copy_is_stored_once(self, client):
        """Clients that report a copy over both channels must not create duplicates."""
        data = register_user(client)
        headers = bearer(data["token"])
        with client.websocket_connect(f"{WS}?token={data['token']}") as ws:
            _receive_until(ws, "device_count")
            save_item(client, headers, "copied once")
            _receive_until(ws, "clipboard_updated")
            ws.send_json({"event": "clipboard_update", "data": {"content": "copied once", "content_type": "text"}})
            _receive_until(ws, "clipboard_updated")

        assert client.get(f"{API}/clipboard/personal", headers=headers).json()["pagination"]["total"] == 1

    def test_sync_request_returns_items_since_timestamp(self, client):
        data = register_user(client)
        headers = bearer(data["token"])
        save_item(client, headers, "first")
        save_item(client, headers, "second")
        with client.websocket_connect(f"{WS}?token={data['token']}") as ws:
            ws.send_json({"event": "sync_request", "data": {"last_sync_timestamp": None}})
            response = _receive_until(ws, "sync_response")
            assert [i["content"] for i in response["items"]] == ["first", "second"]

            ws.send_json({"event": "sync_request", "data": {"last_sync_timestamp": response["sync_timestamp"]}})
            assert _receive_until(ws, "sync_response")["items"] == []


class TestBadMessages:
    def test_protocol_errors_are_reported_without_dropping_the_connection(self, client):
        data = register_user(client)
        with client.websocket_connect(f"{WS}?token={data['token']}") as ws:
            _receive_until(ws, "device_count")

            ws.send_text("this is not json")
            assert _receive_until(ws, "error")["message"] == "Invalid JSON"

            ws.send_json(["not", "an", "object"])
            assert "object" in _receive_until(ws, "error")["message"]

            ws.send_json({"event": "does_not_exist", "data": {}})
            assert "Unknown event" in _receive_until(ws, "error")["message"]

            ws.send_json({"event": "clipboard_update", "data": {"content": "", "content_type": "text"}})
            assert "empty" in _receive_until(ws, "error")["message"]

            ws.send_json({"event": "clipboard_update", "data": {"content": "x", "content_type": "video"}})
            assert "Invalid content type" in _receive_until(ws, "error")["message"]

            # Still usable afterwards.
            ws.send_json({"event": "clipboard_update", "data": {"content": "ok", "content_type": "text"}})
            assert _receive_until(ws, "clipboard_updated")["content"] == "ok"


class TestRevocation:
    def test_logout_closes_the_sessions_socket(self, client):
        data = register_user(client)
        with client.websocket_connect(f"{WS}?token={data['token']}") as ws:
            _receive_until(ws, "device_count")
            assert client.post(f"{API}/auth/logout", headers=bearer(data["token"])).status_code == 200
            _assert_closed_unauthorized(ws)

    def test_logout_on_one_device_leaves_the_other_connected(self, client):
        register_user(client, "keep@example.com", "Keeper1234")
        phone = login_user(client, "keep@example.com", "Keeper1234")
        laptop = login_user(client, "keep@example.com", "Keeper1234")

        with client.websocket_connect(f"{WS}?token={laptop['token']}") as laptop_ws:
            _receive_until(laptop_ws, "device_count")
            client.post(f"{API}/auth/logout", headers=bearer(phone["token"]))

            save_item(client, bearer(laptop["token"]), "still here")
            assert _receive_until(laptop_ws, "clipboard_updated")["content"] == "still here"

    def test_health_of_manager_after_disconnects(self, client):
        from api.v1.websocket.manager import manager

        headers = get_auth_headers(client)
        token = headers["Authorization"].split()[1]
        with client.websocket_connect(f"{WS}?token={token}") as ws:
            _receive_until(ws, "device_count")
            assert manager.active_connection_count == 1
        # Give the server side a request round-trip to finish its cleanup.
        client.get("/health/live")
        assert manager.active_connection_count == 0
        assert manager.active_user_count == 0
