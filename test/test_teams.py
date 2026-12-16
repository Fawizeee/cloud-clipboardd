"""
Teams Endpoint Tests
====================
Tests for team creation, listing, member management, and invite token join.
"""

from test.conftest import register_user, get_auth_headers


class TestTeamCreation:
    def test_create_team(self, client):
        headers = get_auth_headers(client, "team@example.com", "Teams1234")
        resp = client.post("/api/v1/teams", json={"name": "My Team"}, headers=headers)
        assert resp.status_code == 201
        data = resp.json()
        assert data["name"] == "My Team"
        assert "invite_token" in data

    def test_create_duplicate_team(self, client):
        headers = get_auth_headers(client, "dupe@example.com", "DupeTeam123")
        client.post("/api/v1/teams", json={"name": "Unique"}, headers=headers)
        resp = client.post("/api/v1/teams", json={"name": "Unique"}, headers=headers)
        assert resp.status_code == 400


class TestTeamListing:
    def test_list_teams(self, client):
        headers = get_auth_headers(client, "list@example.com", "ListTeam123")
        client.post("/api/v1/teams", json={"name": "Team A"}, headers=headers)
        resp = client.get("/api/v1/teams", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) >= 1


class TestTeamMembers:
    def test_add_member(self, client):
        owner_headers = get_auth_headers(client, "owner@example.com", "Owner12345")
        register_user(client, "member@example.com", "Member1234")

        create_resp = client.post("/api/v1/teams", json={"name": "Test Team"}, headers=owner_headers)
        team_id = str(create_resp.json()["id"])

        resp = client.post(
            f"/api/v1/teams/{team_id}/members",
            json={"email": "member@example.com"},
            headers=owner_headers,
        )
        assert resp.status_code == 200

    def test_list_members(self, client):
        headers = get_auth_headers(client, "members@example.com", "Members123")
        create_resp = client.post("/api/v1/teams", json={"name": "MemberTeam"}, headers=headers)
        team_id = str(create_resp.json()["id"])

        resp = client.get(f"/api/v1/teams/{team_id}/members", headers=headers)
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) >= 1  # owner is a member


class TestTeamJoin:
    def test_join_by_token(self, client):
        owner_headers = get_auth_headers(client, "joinowner@example.com", "JoinOwn123")
        joiner_headers = get_auth_headers(client, "joiner@example.com", "Joiner1234")

        create_resp = client.post("/api/v1/teams", json={"name": "JoinTeam"}, headers=owner_headers)
        invite_token = create_resp.json()["invite_token"]

        resp = client.post(f"/api/v1/teams/join/{invite_token}", headers=joiner_headers)
        assert resp.status_code == 200
        assert resp.json()["name"] == "JoinTeam"


# ── Roles, leaving, removing, deleting ───────────────────────────────────────

from test.conftest import save_item  # noqa: E402


def _team_with_member(client, name="Crew"):
    owner = register_user(client, f"own-{name}@example.com", "Owner12345")
    member = register_user(client, f"mem-{name}@example.com", "Member1234")
    oh = {"Authorization": f"Bearer {owner['token']}"}
    mh = {"Authorization": f"Bearer {member['token']}"}
    team = client.post("/api/v1/teams", json={"name": name}, headers=oh).json()
    client.post(f"/api/v1/teams/join/{team['invite_token']}", headers=mh)
    return team, owner, member, oh, mh


class TestTeamManagement:
    def test_list_includes_role_and_count(self, client):
        team, _o, _m, oh, mh = _team_with_member(client)
        mine = client.get("/api/v1/teams", headers=oh).json()[0]
        assert mine["role"] == "owner" and mine["member_count"] == 2
        theirs = client.get("/api/v1/teams", headers=mh).json()[0]
        assert theirs["role"] == "member"

    def test_members_have_names(self, client):
        team, *_rest, oh, _mh = _team_with_member(client)
        members = client.get(f"/api/v1/teams/{team['id']}/members", headers=oh).json()
        assert all(m["user_name"] for m in members)

    def test_member_can_leave(self, client):
        team, _o, member, _oh, mh = _team_with_member(client)
        resp = client.delete(f"/api/v1/teams/{team['id']}/members/{member['id']}", headers=mh)
        assert resp.status_code == 204
        assert client.get("/api/v1/teams", headers=mh).json() == []

    def test_owner_cannot_leave(self, client):
        team, owner, _m, oh, _mh = _team_with_member(client)
        resp = client.delete(f"/api/v1/teams/{team['id']}/members/{owner['id']}", headers=oh)
        assert resp.status_code == 400

    def test_member_cannot_remove_others(self, client):
        team, owner, _m, _oh, mh = _team_with_member(client)
        resp = client.delete(f"/api/v1/teams/{team['id']}/members/{owner['id']}", headers=mh)
        assert resp.status_code in (400, 403)

    def test_owner_removes_member(self, client):
        team, _o, member, oh, mh = _team_with_member(client)
        resp = client.delete(f"/api/v1/teams/{team['id']}/members/{member['id']}", headers=oh)
        assert resp.status_code == 204
        assert client.get(f"/api/v1/clipboard/team?group_id={team['id']}", headers=mh).status_code == 403

    def test_only_owner_deletes_team(self, client):
        team, _o, _m, oh, mh = _team_with_member(client)
        assert client.delete(f"/api/v1/teams/{team['id']}", headers=mh).status_code == 403
        item = save_item(client, oh, "shared before delete")
        client.post(
            "/api/v1/clipboard/team/share",
            json={"clipboard_item_id": item["id"], "share_with_group": team["name"]},
            headers=oh,
        )
        assert client.delete(f"/api/v1/teams/{team['id']}", headers=oh).status_code == 204
        assert client.get("/api/v1/teams", headers=mh).json() == []
