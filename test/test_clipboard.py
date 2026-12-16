"""
Clipboard Endpoint Tests
========================
CRUD, pagination, filtering, search, deduplication, expiry and isolation
between users.
"""

from datetime import timedelta

from core.config import settings
from core.datetime_utils import utcnow
from db.models.clipboard import ClipboardItem
from test.conftest import API, get_auth_headers, save_item

MISSING_ID = "00000000-0000-0000-0000-000000000000"


def _list(client, headers, **params):
    resp = client.get(f"{API}/clipboard/personal", params=params, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


class TestAuthRequired:
    def test_every_clipboard_route_requires_a_token(self, client):
        assert client.get(f"{API}/clipboard/personal").status_code == 401
        body = {"content": "x", "content_type": "text"}
        assert client.post(f"{API}/clipboard/personal", json=body).status_code == 401
        assert client.get(f"{API}/clipboard/personal/search", params={"q": "x"}).status_code == 401
        assert client.get(f"{API}/clipboard/personal/{MISSING_ID}").status_code == 401
        assert client.delete(f"{API}/clipboard/personal/{MISSING_ID}").status_code == 401


class TestCreate:
    def test_create_item(self, client):
        headers = get_auth_headers(client)
        data = save_item(client, headers, "hello world", source_device_name="Laptop")
        assert data["content"] == "hello world"
        assert data["content_type"] == "text"
        assert data["content_size"] == len("hello world")
        assert "user_id" not in data

    def test_timestamps_are_utc_aware(self, client):
        data = save_item(client, get_auth_headers(client))
        assert data["created_at"].endswith(("Z", "+00:00"))

    def test_invalid_content_type(self, client):
        headers = get_auth_headers(client)
        resp = client.post(f"{API}/clipboard/personal", json={"content": "x", "content_type": "video"}, headers=headers)
        assert resp.status_code == 422

    def test_empty_content_is_rejected(self, client):
        headers = get_auth_headers(client)
        resp = client.post(f"{API}/clipboard/personal", json={"content": "", "content_type": "text"}, headers=headers)
        assert resp.status_code == 422

    def test_oversized_content_is_rejected(self, client, monkeypatch):
        monkeypatch.setattr(settings, "MAX_CLIPBOARD_CONTENT_BYTES", 10)
        headers = get_auth_headers(client)
        resp = client.post(
            f"{API}/clipboard/personal", json={"content": "x" * 11, "content_type": "text"}, headers=headers
        )
        assert resp.status_code == 422
        assert "too large" in resp.json()["detail"]

    def test_consecutive_duplicate_is_not_stored_twice(self, client):
        headers = get_auth_headers(client)
        first = save_item(client, headers, "same")
        second = save_item(client, headers, "same")
        assert first["id"] == second["id"]
        assert _list(client, headers)["pagination"]["total"] == 1

    def test_non_consecutive_duplicate_is_stored(self, client):
        headers = get_auth_headers(client)
        save_item(client, headers, "a")
        save_item(client, headers, "b")
        save_item(client, headers, "a")
        assert _list(client, headers)["pagination"]["total"] == 3

    def test_unicode_content_round_trips(self, client):
        headers = get_auth_headers(client)
        text = "héllo 🌍 日本語"
        item = save_item(client, headers, text)
        assert item["content_size"] == len(text.encode("utf-8"))
        fetched = client.get(f"{API}/clipboard/personal/{item['id']}", headers=headers).json()
        assert fetched["content"] == text


class TestRead:
    def test_list_is_newest_first_and_paginated(self, client):
        headers = get_auth_headers(client)
        for i in range(5):
            save_item(client, headers, f"item {i}")

        page1 = _list(client, headers, page=1, limit=2)
        assert [i["content"] for i in page1["items"]] == ["item 4", "item 3"]
        assert page1["pagination"] == {"page": 1, "limit": 2, "total": 5, "total_pages": 3}

        page3 = _list(client, headers, page=3, limit=2)
        assert [i["content"] for i in page3["items"]] == ["item 0"]

        asc = _list(client, headers, sort_order="asc", limit=1)
        assert asc["items"][0]["content"] == "item 0"

    def test_pagination_bounds_are_validated(self, client):
        headers = get_auth_headers(client)
        assert client.get(f"{API}/clipboard/personal", params={"page": 0}, headers=headers).status_code == 422
        assert client.get(f"{API}/clipboard/personal", params={"limit": 101}, headers=headers).status_code == 422
        assert client.get(f"{API}/clipboard/personal", params={"sort_order": "up"}, headers=headers).status_code == 422
        bad_type = client.get(f"{API}/clipboard/personal", params={"content_type": "nope"}, headers=headers)
        assert bad_type.status_code == 422

    def test_filter_by_content_type(self, client):
        headers = get_auth_headers(client)
        save_item(client, headers, "plain")
        save_item(client, headers, "https://example.com", content_type="url")

        urls = _list(client, headers, content_type="url")
        assert [i["content"] for i in urls["items"]] == ["https://example.com"]

    def test_get_single_item_counts_access_without_touching_updated_at(self, client):
        headers = get_auth_headers(client)
        item = save_item(client, headers)
        first = client.get(f"{API}/clipboard/personal/{item['id']}", headers=headers).json()
        second = client.get(f"{API}/clipboard/personal/{item['id']}", headers=headers).json()
        assert (first["access_count"], second["access_count"]) == (1, 2)
        assert second["updated_at"] == item["updated_at"]

    def test_get_missing_item(self, client):
        headers = get_auth_headers(client)
        assert client.get(f"{API}/clipboard/personal/{MISSING_ID}", headers=headers).status_code == 404
        assert client.get(f"{API}/clipboard/personal/not-a-uuid", headers=headers).status_code == 422

    def test_expired_items_are_hidden(self, client, db_session):
        headers = get_auth_headers(client)
        keep = save_item(client, headers, "keep")
        gone = save_item(client, headers, "gone")
        db_session.query(ClipboardItem).filter(ClipboardItem.content == "gone").update(
            {ClipboardItem.expires_at: utcnow() - timedelta(minutes=1)}
        )
        db_session.commit()

        assert [i["id"] for i in _list(client, headers)["items"]] == [keep["id"]]
        assert client.get(f"{API}/clipboard/personal/{gone['id']}", headers=headers).status_code == 404
        found = client.get(f"{API}/clipboard/personal/search", params={"q": "gone"}, headers=headers).json()
        assert found["items"] == []


class TestSearch:
    def test_search_is_case_insensitive_substring(self, client):
        headers = get_auth_headers(client)
        save_item(client, headers, "Meeting notes for Monday")
        save_item(client, headers, "grocery list")

        resp = client.get(f"{API}/clipboard/personal/search", params={"q": "MEETING"}, headers=headers)
        assert resp.status_code == 200
        assert [i["content"] for i in resp.json()["items"]] == ["Meeting notes for Monday"]

    def test_search_treats_wildcards_literally(self, client):
        headers = get_auth_headers(client)
        save_item(client, headers, "100% done")
        save_item(client, headers, "nothing special")

        percent = client.get(f"{API}/clipboard/personal/search", params={"q": "%"}, headers=headers).json()
        assert [i["content"] for i in percent["items"]] == ["100% done"]
        underscore = client.get(f"{API}/clipboard/personal/search", params={"q": "_"}, headers=headers).json()
        assert underscore["items"] == []

    def test_search_requires_a_query(self, client):
        headers = get_auth_headers(client)
        assert client.get(f"{API}/clipboard/personal/search", headers=headers).status_code == 422


class TestUpdate:
    def test_update_content_and_flags(self, client):
        headers = get_auth_headers(client)
        item = save_item(client, headers, "before")
        resp = client.patch(
            f"{API}/clipboard/personal/{item['id']}",
            json={"content": "after", "is_favorite": True, "is_pinned": True},
            headers=headers,
        )
        assert resp.status_code == 200
        data = resp.json()
        assert (data["content"], data["is_favorite"], data["is_pinned"]) == ("after", True, True)
        assert data["content_preview"] == "after"
        assert data["content_size"] == 5

    def test_move_into_and_out_of_a_folder(self, client):
        headers = get_auth_headers(client)
        folder = client.post(f"{API}/folders", json={"name": "Work"}, headers=headers).json()
        item = save_item(client, headers)
        url = f"{API}/clipboard/personal/{item['id']}"

        assert client.patch(url, json={"folder_id": folder["id"]}, headers=headers).json()["folder_id"] == folder["id"]
        # A patch that does not mention folder_id leaves it alone…
        assert client.patch(url, json={"is_favorite": True}, headers=headers).json()["folder_id"] == folder["id"]
        # …and an explicit null removes it.
        assert client.patch(url, json={"folder_id": None}, headers=headers).json()["folder_id"] is None

    def test_filter_by_folder(self, client):
        headers = get_auth_headers(client)
        folder = client.post(f"{API}/folders", json={"name": "Work"}, headers=headers).json()
        save_item(client, headers, "loose")
        save_item(client, headers, "filed", folder_id=folder["id"])

        filed = _list(client, headers, folder_id=folder["id"])
        assert [i["content"] for i in filed["items"]] == ["filed"]

    def test_cannot_file_into_someone_elses_folder(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        alice_folder = client.post(f"{API}/folders", json={"name": "Private"}, headers=alice).json()

        resp = client.post(
            f"{API}/clipboard/personal",
            json={"content": "x", "content_type": "text", "folder_id": alice_folder["id"]},
            headers=bob,
        )
        assert resp.status_code == 404

        item = save_item(client, bob)
        resp = client.patch(
            f"{API}/clipboard/personal/{item['id']}", json={"folder_id": alice_folder["id"]}, headers=bob
        )
        assert resp.status_code == 404

    def test_update_missing_item(self, client):
        headers = get_auth_headers(client)
        resp = client.patch(f"{API}/clipboard/personal/{MISSING_ID}", json={"content": "x"}, headers=headers)
        assert resp.status_code == 404


class TestDelete:
    def test_delete_is_soft_and_hides_the_item(self, client, db_session):
        headers = get_auth_headers(client)
        item = save_item(client, headers)

        assert client.delete(f"{API}/clipboard/personal/{item['id']}", headers=headers).status_code == 200
        assert _list(client, headers)["items"] == []
        assert client.get(f"{API}/clipboard/personal/{item['id']}", headers=headers).status_code == 404
        # Second delete: already gone.
        assert client.delete(f"{API}/clipboard/personal/{item['id']}", headers=headers).status_code == 404

        row = db_session.query(ClipboardItem).one()
        assert row.is_deleted is True and row.deleted_at is not None

    def test_recopying_after_delete_creates_a_new_item(self, client):
        headers = get_auth_headers(client)
        first = save_item(client, headers, "again")
        client.delete(f"{API}/clipboard/personal/{first['id']}", headers=headers)
        second = save_item(client, headers, "again")
        assert second["id"] != first["id"]


class TestClearAll:
    def test_clear_all_soft_deletes_every_item(self, client, db_session):
        headers = get_auth_headers(client)
        for text in ("one", "two", "three"):
            save_item(client, headers, text)

        resp = client.delete(f"{API}/clipboard/personal", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["deleted"] == 3
        assert _list(client, headers)["items"] == []
        assert all(row.is_deleted and row.deleted_at for row in db_session.query(ClipboardItem).all())

    def test_clear_all_with_nothing_to_clear(self, client):
        headers = get_auth_headers(client)
        resp = client.delete(f"{API}/clipboard/personal", headers=headers)
        assert resp.status_code == 200
        assert resp.json()["deleted"] == 0

    def test_clear_all_only_touches_the_callers_items(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        save_item(client, alice, "alice keeps this")
        save_item(client, bob, "bob clears this")

        client.delete(f"{API}/clipboard/personal", headers=bob)
        assert [i["content"] for i in _list(client, alice)["items"]] == ["alice keeps this"]
        assert _list(client, bob)["items"] == []

    def test_clear_all_requires_a_token(self, client):
        assert client.delete(f"{API}/clipboard/personal").status_code == 401

    def test_copying_again_after_clear_all_works(self, client):
        headers = get_auth_headers(client)
        save_item(client, headers, "again")
        client.delete(f"{API}/clipboard/personal", headers=headers)
        save_item(client, headers, "again")
        assert [i["content"] for i in _list(client, headers)["items"]] == ["again"]


class TestIsolation:
    def test_users_cannot_see_or_modify_each_others_items(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        secret = save_item(client, alice, "alice's secret")
        url = f"{API}/clipboard/personal/{secret['id']}"

        assert _list(client, bob)["items"] == []
        assert client.get(url, headers=bob).status_code == 404
        assert client.patch(url, json={"content": "pwned"}, headers=bob).status_code == 404
        assert client.delete(url, headers=bob).status_code == 404
        found = client.get(f"{API}/clipboard/personal/search", params={"q": "secret"}, headers=bob).json()
        assert found["items"] == []

        # Untouched for Alice.
        assert client.get(url, headers=alice).json()["content"] == "alice's secret"


class TestFileUpload:
    def test_upload_reports_not_implemented(self, client):
        headers = get_auth_headers(client)
        resp = client.post(f"{API}/clipboard/files", files={"file": ("a.txt", b"hello")}, headers=headers)
        assert resp.status_code == 501
        assert resp.json()["error"]["code"] == "NOT_IMPLEMENTED"
