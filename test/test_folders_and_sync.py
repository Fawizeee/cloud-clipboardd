"""
Folder and Sync Endpoint Tests
"""

from datetime import timedelta

from core.datetime_utils import utcnow
from test.conftest import API, get_auth_headers, save_item

MISSING_ID = "00000000-0000-0000-0000-000000000000"
EPOCH = "1970-01-01T00:00:00Z"


class TestFolders:
    def test_create_list_update_delete(self, client):
        headers = get_auth_headers(client)
        created = client.post(
            f"{API}/folders", json={"name": "Work", "color": "#6C63FF", "icon": "briefcase"}, headers=headers
        )
        assert created.status_code == 201, created.text
        folder = created.json()
        assert (folder["name"], folder["color"], folder["sort_order"]) == ("Work", "#6C63FF", 0)

        assert [f["name"] for f in client.get(f"{API}/folders", headers=headers).json()] == ["Work"]

        updated = client.patch(
            f"{API}/folders/{folder['id']}", json={"name": "Office", "sort_order": 3}, headers=headers
        )
        assert updated.status_code == 200
        assert (updated.json()["name"], updated.json()["sort_order"]) == ("Office", 3)

        assert client.delete(f"{API}/folders/{folder['id']}", headers=headers).status_code == 200
        assert client.get(f"{API}/folders", headers=headers).json() == []

    def test_duplicate_name_in_same_location_conflicts(self, client):
        headers = get_auth_headers(client)
        client.post(f"{API}/folders", json={"name": "Work"}, headers=headers)
        assert client.post(f"{API}/folders", json={"name": "Work"}, headers=headers).status_code == 409

    def test_validation(self, client):
        headers = get_auth_headers(client)
        assert client.post(f"{API}/folders", json={"name": ""}, headers=headers).status_code == 422
        assert client.post(f"{API}/folders", json={"name": "x", "color": "red"}, headers=headers).status_code == 422
        assert client.post(f"{API}/folders", json={"name": "x" * 256}, headers=headers).status_code == 422

    def test_nested_folder_requires_an_owned_parent(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        parent = client.post(f"{API}/folders", json={"name": "Parent"}, headers=alice).json()

        child = client.post(f"{API}/folders", json={"name": "Child", "parent_id": parent["id"]}, headers=alice)
        assert child.status_code == 201
        assert child.json()["parent_id"] == parent["id"]

        stolen = client.post(f"{API}/folders", json={"name": "Sneaky", "parent_id": parent["id"]}, headers=bob)
        assert stolen.status_code == 404

    def test_deleting_a_folder_keeps_its_items_and_subfolders(self, client):
        headers = get_auth_headers(client)
        parent = client.post(f"{API}/folders", json={"name": "Parent"}, headers=headers).json()
        client.post(f"{API}/folders", json={"name": "Child", "parent_id": parent["id"]}, headers=headers)
        item = save_item(client, headers, "filed", folder_id=parent["id"])

        assert client.delete(f"{API}/folders/{parent['id']}", headers=headers).status_code == 200

        fetched = client.get(f"{API}/clipboard/personal/{item['id']}", headers=headers).json()
        assert fetched["folder_id"] is None
        remaining = client.get(f"{API}/folders", headers=headers).json()
        assert [(f["name"], f["parent_id"]) for f in remaining] == [("Child", None)]

    def test_folders_are_private_to_their_owner(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        folder = client.post(f"{API}/folders", json={"name": "Mine"}, headers=alice).json()

        assert client.get(f"{API}/folders", headers=bob).json() == []
        assert client.patch(f"{API}/folders/{folder['id']}", json={"name": "x"}, headers=bob).status_code == 404
        assert client.delete(f"{API}/folders/{folder['id']}", headers=bob).status_code == 404
        assert client.delete(f"{API}/folders/{MISSING_ID}", headers=alice).status_code == 404


class TestSync:
    def _trigger(self, client, headers, since=EPOCH, device_id="unregistered-device"):
        resp = client.post(
            f"{API}/sync/trigger", json={"device_id": device_id, "last_sync_timestamp": since}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    def test_first_sync_returns_everything(self, client):
        headers = get_auth_headers(client)
        save_item(client, headers, "one")
        save_item(client, headers, "two")

        body = self._trigger(client, headers)
        assert [(i["content"], i["action"]) for i in body["items_to_sync"]] == [("one", "create"), ("two", "create")]
        assert body["sync_id"]

    def test_incremental_sync_only_returns_changes(self, client):
        headers = get_auth_headers(client)
        old = save_item(client, headers, "old")
        kept = save_item(client, headers, "kept")
        checkpoint = self._trigger(client, headers)["sync_timestamp"]

        assert self._trigger(client, headers, since=checkpoint)["items_to_sync"] == []

        save_item(client, headers, "new")
        client.patch(f"{API}/clipboard/personal/{kept['id']}", json={"content": "kept v2"}, headers=headers)
        client.delete(f"{API}/clipboard/personal/{old['id']}", headers=headers)

        changes = {i["id"]: i for i in self._trigger(client, headers, since=checkpoint)["items_to_sync"]}
        assert len(changes) == 3
        assert changes[old["id"]]["action"] == "delete"
        assert changes[old["id"]]["content"] is None
        assert changes[kept["id"]]["action"] == "update"
        assert changes[kept["id"]]["content"] == "kept v2"
        assert {i["action"] for i in changes.values()} == {"create", "update", "delete"}

    def test_accepts_naive_and_offset_timestamps(self, client):
        headers = get_auth_headers(client)
        save_item(client, headers)
        future = (utcnow() + timedelta(days=1)).isoformat()
        assert self._trigger(client, headers, since=future)["items_to_sync"] == []
        assert len(self._trigger(client, headers, since="2000-01-01T00:00:00")["items_to_sync"]) == 1
        assert len(self._trigger(client, headers, since="2000-01-01T05:00:00+05:00")["items_to_sync"]) == 1

    def test_sync_is_scoped_to_the_user(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        save_item(client, alice, "alice only")
        assert self._trigger(client, bob)["items_to_sync"] == []

    def test_foreign_or_unknown_device_id_does_not_break_sync(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        device = client.post(f"{API}/device", json={
            "device_name": "Alice phone", "device_type": "mobile", "platform": "ios",
        }, headers=alice).json()

        self._trigger(client, bob, device_id=device["id"])       # someone else's device
        self._trigger(client, bob, device_id=MISSING_ID)          # valid UUID, no such device
        self._trigger(client, alice, device_id=device["id"])      # own device

    def test_status_reports_devices_and_last_sync(self, client):
        headers = get_auth_headers(client)
        before = client.get(f"{API}/sync/status", headers=headers).json()
        assert before == {"last_sync": None, "pending_items": 0, "conflict_items": 0, "devices": []}

        client.post(f"{API}/device", json={
            "device_name": "Laptop", "device_type": "desktop", "platform": "windows",
        }, headers=headers)
        self._trigger(client, headers)

        after = client.get(f"{API}/sync/status", headers=headers).json()
        assert after["last_sync"] is not None
        assert [(d["name"], d["status"]) for d in after["devices"]] == [("Laptop", "online")]

    def test_sync_requires_auth(self, client):
        assert client.get(f"{API}/sync/status").status_code == 401
        assert client.post(
            f"{API}/sync/trigger", json={"device_id": "x", "last_sync_timestamp": EPOCH}
        ).status_code == 401


class TestDeviceIsolation:
    def test_devices_are_private_to_their_owner(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        device = client.post(f"{API}/device", json={
            "device_name": "Alice phone", "device_type": "mobile", "platform": "ios",
        }, headers=alice).json()

        assert client.get(f"{API}/device", headers=bob).json() == []
        assert client.delete(f"{API}/device/{device['id']}", headers=bob).status_code == 404
        assert client.post(f"{API}/device/{device['id']}/heartbeat", headers=bob).status_code == 404

    def test_removed_device_is_no_longer_listed(self, client):
        headers = get_auth_headers(client)
        device = client.post(f"{API}/device", json={
            "device_name": "Old phone", "device_type": "mobile", "platform": "android",
        }, headers=headers).json()
        client.delete(f"{API}/device/{device['id']}", headers=headers)
        assert client.get(f"{API}/device", headers=headers).json() == []

    def test_upsert_does_not_duplicate(self, client):
        headers = get_auth_headers(client)
        payload = {"device_name": "Phone", "device_type": "mobile", "platform": "android", "app_version": "1.0.0"}
        first = client.post(f"{API}/device", json=payload, headers=headers).json()
        second = client.post(f"{API}/device", json={**payload, "app_version": "1.1.0"}, headers=headers).json()
        assert first["id"] == second["id"]
        assert second["app_version"] == "1.1.0"
        assert len(client.get(f"{API}/device", headers=headers).json()) == 1
