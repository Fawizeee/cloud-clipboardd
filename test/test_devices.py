"""
Device Endpoint Tests
=====================
Tests for device registration, listing, removal, and heartbeat.
"""

from test.conftest import get_auth_headers


DEVICE_PAYLOAD = {
    "device_name": "Test Phone",
    "device_type": "mobile",
    "platform": "android",
    "os_version": "14",
    "app_version": "1.0.0",
}


class TestDeviceRegistration:
    def test_register_device(self, client):
        headers = get_auth_headers(client, "dev@example.com", "Device1234")
        resp = client.post("/api/v1/device", json=DEVICE_PAYLOAD, headers=headers)
        assert resp.status_code == 201
        data = resp.json()
        assert data["device_name"] == "Test Phone"
        assert data["platform"] == "android"

    def test_register_device_upsert(self, client):
        headers = get_auth_headers(client, "upsert@example.com", "Upsert1234")
        # Register twice — should upsert
        client.post("/api/v1/device", json=DEVICE_PAYLOAD, headers=headers)
        resp = client.post("/api/v1/device", json=DEVICE_PAYLOAD, headers=headers)
        assert resp.status_code == 201  # upsert returns same

    def test_register_device_invalid_platform(self, client):
        headers = get_auth_headers(client, "bad@example.com", "BadPlat1234")
        payload = {**DEVICE_PAYLOAD, "platform": "blackberry"}
        resp = client.post("/api/v1/device", json=payload, headers=headers)
        assert resp.status_code == 422


class TestDeviceListing:
    def test_list_devices(self, client):
        headers = get_auth_headers(client, "list@example.com", "Listed1234")
        client.post("/api/v1/device", json=DEVICE_PAYLOAD, headers=headers)
        resp = client.get("/api/v1/device", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) >= 1


class TestDeviceRemoval:
    def test_remove_device(self, client):
        headers = get_auth_headers(client, "rm@example.com", "Remove1234")
        create_resp = client.post("/api/v1/device", json=DEVICE_PAYLOAD, headers=headers)
        device_id = create_resp.json()["id"]
        resp = client.delete(f"/api/v1/device/{device_id}", headers=headers)
        assert resp.status_code == 200

    def test_remove_nonexistent_device(self, client):
        headers = get_auth_headers(client, "rmne@example.com", "RmNone1234")
        resp = client.delete("/api/v1/device/00000000-0000-0000-0000-000000000000", headers=headers)
        assert resp.status_code == 404


class TestDeviceHeartbeat:
    def test_heartbeat(self, client):
        headers = get_auth_headers(client, "hb@example.com", "Heart1234")
        create_resp = client.post("/api/v1/device", json=DEVICE_PAYLOAD, headers=headers)
        device_id = create_resp.json()["id"]
        resp = client.post(f"/api/v1/device/{device_id}/heartbeat", headers=headers)
        assert resp.status_code == 200
        assert "last_seen" in resp.json()
