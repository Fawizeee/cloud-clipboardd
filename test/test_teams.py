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
