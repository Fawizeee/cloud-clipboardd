"""
Sharing Tests
=============
User-to-user sharing and team (group) clipboards, including the access rules.
"""

from test.conftest import API, get_auth_headers, register_user, bearer, save_item


def _share(client, headers, item_id, **target):
    return client.post(f"{API}/clipboard/team/share", json={"clipboard_item_id": item_id, **target}, headers=headers)


def _team(client, headers, name="Team"):
    resp = client.post(f"{API}/teams", json={"name": name}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


class TestShareWithUser:
    def test_shared_item_appears_in_recipients_clipboard(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        item = save_item(client, alice, "for bob")

        resp = _share(client, alice, item["id"], share_with_email="BOB@example.com")
        assert resp.status_code == 200, resp.text

        items = client.get(f"{API}/clipboard/personal", headers=bob).json()["items"]
        assert [i["content"] for i in items] == ["for bob"]
        assert items[0]["shared_by"] == "📨 Test User"

        # The recipient can read it in the list but does not own it.
        assert client.delete(f"{API}/clipboard/personal/{item['id']}", headers=bob).status_code == 404

    def test_sharing_twice_conflicts(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        register_user(client, "bob@example.com")
        item = save_item(client, alice)
        assert _share(client, alice, item["id"], share_with_email="bob@example.com").status_code == 200
        assert _share(client, alice, item["id"], share_with_email="bob@example.com").status_code == 409

    def test_share_validation(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        item = save_item(client, alice)
        assert _share(client, alice, item["id"]).status_code == 400
        assert _share(client, alice, item["id"], share_with_email="alice@example.com").status_code == 400
        assert _share(client, alice, item["id"], share_with_email="ghost@example.com").status_code == 404
        assert _share(
            client, alice, item["id"], share_with_email="x@example.com", permission="admin"
        ).status_code == 422

    def test_cannot_share_an_item_you_do_not_own(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        register_user(client, "carol@example.com")
        item = save_item(client, alice)
        assert _share(client, bob, item["id"], share_with_email="carol@example.com").status_code == 404

    def test_deleted_item_disappears_for_the_recipient(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        item = save_item(client, alice)
        _share(client, alice, item["id"], share_with_email="bob@example.com")
        client.delete(f"{API}/clipboard/personal/{item['id']}", headers=alice)
        assert client.get(f"{API}/clipboard/personal", headers=bob).json()["items"] == []


class TestTeamClipboard:
    def test_member_shares_and_other_members_see_it(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        team = _team(client, alice, "Design")
        assert client.post(f"{API}/teams/join/{team['invite_token']}", headers=bob).status_code == 200

        item = save_item(client, alice, "team note")
        assert _share(client, alice, item["id"], share_with_group="Design").status_code == 200
        assert _share(client, alice, item["id"], share_with_group="Design").status_code == 409

        resp = client.get(f"{API}/clipboard/team", params={"group_id": team["id"]}, headers=bob)
        assert resp.status_code == 200
        body = resp.json()
        assert [i["content"] for i in body["items"]] == ["team note"]
        assert body["items"][0]["shared_by"] == "Test User"
        assert body["pagination"]["total"] == 1

        # Team items do not leak into the personal list.
        assert client.get(f"{API}/clipboard/personal", headers=bob).json()["items"] == []

    def test_non_member_cannot_read_a_team_clipboard(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        mallory = get_auth_headers(client, "mallory@example.com")
        team = _team(client, alice)
        resp = client.get(f"{API}/clipboard/team", params={"group_id": team["id"]}, headers=mallory)
        assert resp.status_code == 403

    def test_non_member_cannot_post_into_a_team(self, client):
        """Knowing a team's name must not be enough to push content to its members."""
        alice = get_auth_headers(client, "alice@example.com")
        mallory = get_auth_headers(client, "mallory@example.com")
        team = _team(client, alice, "Finance")
        spam = save_item(client, mallory, "spam")

        resp = _share(client, mallory, spam["id"], share_with_group="Finance")
        assert resp.status_code == 404
        items = client.get(f"{API}/clipboard/team", params={"group_id": team["id"]}, headers=alice).json()["items"]
        assert items == []


class TestTeamMembership:
    def test_only_owner_or_admin_can_add_members(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        register_user(client, "carol@example.com")
        team = _team(client, alice)
        client.post(f"{API}/teams/join/{team['invite_token']}", headers=bob)

        denied = client.post(f"{API}/teams/{team['id']}/members", json={"email": "carol@example.com"}, headers=bob)
        assert denied.status_code == 403

        added = client.post(f"{API}/teams/{team['id']}/members", json={"email": "carol@example.com"}, headers=alice)
        assert added.status_code == 200
        assert added.json()["role"] == "member"

        again = client.post(f"{API}/teams/{team['id']}/members", json={"email": "carol@example.com"}, headers=alice)
        assert again.status_code == 400
        missing = client.post(f"{API}/teams/{team['id']}/members", json={"email": "ghost@example.com"}, headers=alice)
        assert missing.status_code == 404

    def test_members_list_shows_roles_and_emails(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        team = _team(client, alice)
        client.post(f"{API}/teams/join/{team['invite_token']}", headers=bob)

        members = client.get(f"{API}/teams/{team['id']}/members", headers=bob).json()
        assert {(m["user_email"], m["role"]) for m in members} == {
            ("alice@example.com", "owner"), ("bob@example.com", "member"),
        }

    def test_non_member_cannot_list_members(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        mallory = get_auth_headers(client, "mallory@example.com")
        team = _team(client, alice)
        assert client.get(f"{API}/teams/{team['id']}/members", headers=mallory).status_code == 403

    def test_join_is_idempotent_and_rejects_bad_tokens(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob_data = register_user(client, "bob@example.com")
        bob = bearer(bob_data["token"])
        team = _team(client, alice)

        assert client.post(f"{API}/teams/join/{team['invite_token']}", headers=bob).status_code == 200
        assert client.post(f"{API}/teams/join/{team['invite_token']}", headers=bob).status_code == 200
        assert len(client.get(f"{API}/teams/{team['id']}/members", headers=alice).json()) == 2
        assert client.post(f"{API}/teams/join/wrong-token", headers=bob).status_code == 404

    def test_teams_list_only_contains_own_teams(self, client):
        alice = get_auth_headers(client, "alice@example.com")
        bob = get_auth_headers(client, "bob@example.com")
        _team(client, alice, "Alice's team")
        assert client.get(f"{API}/teams", headers=bob).json() == []
