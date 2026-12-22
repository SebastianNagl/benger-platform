"""Behavioural tests for invite links into organizations and groups.

Covers who may create links and with which roles (the same authority and
role cap as email invitations), expiry, revocation, the use cap, the public
lookup's answers for unusable links, joining as a signed-in user, the
redemption record, sign-up through a link (membership only after the email
confirmation), and that joining an organization opens none of its private
projects.

Permission map under ``test_org`` (fixtures/evaluation.py):
  * test_users[0] -> superadmin + ORG_ADMIN
  * test_users[1] -> CONTRIBUTOR
  * test_users[2] -> ANNOTATOR
  * test_users[3] -> ORG_ADMIN (not superadmin)
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from models import (
    InviteLink,
    InviteLinkRedemption,
    OrganizationGroup,
    OrganizationGroupMembership,
    OrganizationMembership,
    OrganizationRole,
    User,
)


def _uid() -> str:
    return str(uuid.uuid4())


def _bearer(user) -> dict:
    from auth_module import create_access_token

    return {"Authorization": f"Bearer {create_access_token(data={'user_id': user.id})}"}


def _make_user(test_db, email=None, name="Link User", email_verified=True) -> User:
    email = email or f"link-{uuid.uuid4().hex[:10]}@example.com"
    user = User(
        id=_uid(),
        username=email,
        email=email,
        name=name,
        hashed_password="hashed",
        is_active=True,
        email_verified=email_verified,
    )
    test_db.add(user)
    test_db.commit()
    return user


def _group(test_db, org_id, name=None, is_active=True) -> OrganizationGroup:
    group = OrganizationGroup(
        id=_uid(),
        organization_id=org_id,
        name=name or f"Lehrstuhl {uuid.uuid4().hex[:6]}",
        is_active=is_active,
    )
    test_db.add(group)
    test_db.commit()
    return group


def _member(test_db, user_id, org_id, role=OrganizationRole.ANNOTATOR, is_active=True):
    m = OrganizationMembership(
        id=_uid(), user_id=user_id, organization_id=org_id, role=role, is_active=is_active
    )
    test_db.add(m)
    test_db.commit()
    return m


def _group_member(test_db, user_id, group_id, role):
    gm = OrganizationGroupMembership(id=_uid(), group_id=group_id, user_id=user_id, role=role)
    test_db.add(gm)
    test_db.commit()
    return gm


def _future(days=14) -> str:
    return (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()


def _create(client, user, **body):
    payload = {"expires_at": _future(), **body}
    return client.post("/api/invite-links", json=payload, headers=_bearer(user))


def _org_membership(test_db, user_id, org_id):
    test_db.expire_all()
    return (
        test_db.query(OrganizationMembership)
        .filter(
            OrganizationMembership.user_id == user_id,
            OrganizationMembership.organization_id == org_id,
        )
        .first()
    )


def _group_membership(test_db, user_id, group_id):
    test_db.expire_all()
    return (
        test_db.query(OrganizationGroupMembership)
        .filter(
            OrganizationGroupMembership.user_id == user_id,
            OrganizationGroupMembership.group_id == group_id,
        )
        .first()
    )


def _link_row(test_db, link_id) -> InviteLink:
    test_db.expire_all()
    return test_db.query(InviteLink).filter(InviteLink.id == link_id).first()


@pytest.mark.integration
class TestCreateInviteLink:
    def test_org_admin_creates_link_with_lowest_role_by_default(
        self, client, test_db, test_users, test_org
    ):
        resp = _create(client, test_users[3], organization_id=test_org.id, label=" Kurs A ")
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["role"] == "ANNOTATOR"
        assert body["group_id"] is None and body["group_role"] is None
        assert body["status"] == "active"
        assert body["label"] == "Kurs A"
        assert body["use_count"] == 0
        assert body["created_by_name"] == test_users[3].name
        token = body["token"]
        # 256 bits from the CSPRNG, URL-safe base64.
        assert len(token) >= 43

        row = _link_row(test_db, body["id"])
        # The token is neither stored in clear nor as its own ciphertext.
        assert row.token_hash != token and len(row.token_hash) == 64
        assert token not in row.token_encrypted
        assert row.created_by == test_users[3].id

    def test_tokens_are_unique(self, client, test_db, test_users, test_org):
        tokens = {
            _create(client, test_users[3], organization_id=test_org.id).json()["token"]
            for _ in range(5)
        }
        assert len(tokens) == 5

    @pytest.mark.parametrize("index", [1, 2])
    def test_non_admin_members_cannot_create(self, client, test_users, test_org, index):
        resp = _create(client, test_users[index], organization_id=test_org.id)
        assert resp.status_code == 403

    def test_outsider_cannot_create(self, client, test_db, test_org):
        resp = _create(client, _make_user(test_db), organization_id=test_org.id)
        assert resp.status_code == 403

    def test_org_admin_may_grant_any_org_role(self, client, test_users, test_org):
        resp = _create(client, test_users[3], organization_id=test_org.id, role="CONTRIBUTOR")
        assert resp.status_code == 201
        assert resp.json()["role"] == "CONTRIBUTOR"

    def test_group_admin_creates_link_into_own_group(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        admin = test_users[2]  # org ANNOTATOR, group Admin
        _group_member(test_db, admin.id, group.id, OrganizationRole.ORG_ADMIN)

        resp = _create(
            client,
            admin,
            organization_id=test_org.id,
            group_id=group.id,
            group_role="CONTRIBUTOR",
        )
        assert resp.status_code == 201, resp.text
        body = resp.json()
        assert body["group_id"] == group.id
        assert body["group_role"] == "CONTRIBUTOR"
        assert body["group_name"] == group.name
        assert body["role"] == "ANNOTATOR"

    def test_group_link_defaults_to_lowest_group_role(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        resp = _create(client, test_users[3], organization_id=test_org.id, group_id=group.id)
        assert resp.status_code == 201
        assert resp.json()["group_role"] == "ANNOTATOR"

    def test_group_admin_cannot_grant_a_higher_org_role(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        admin = test_users[2]
        _group_member(test_db, admin.id, group.id, OrganizationRole.ORG_ADMIN)
        resp = _create(
            client,
            admin,
            organization_id=test_org.id,
            group_id=group.id,
            group_role="ANNOTATOR",
            role="CONTRIBUTOR",
        )
        assert resp.status_code == 403

    def test_group_admin_cannot_create_org_wide_link(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        admin = test_users[2]
        _group_member(test_db, admin.id, group.id, OrganizationRole.ORG_ADMIN)
        resp = _create(client, admin, organization_id=test_org.id)
        assert resp.status_code == 403

    def test_group_member_without_admin_role_cannot_create(
        self, client, test_db, test_users, test_org
    ):
        group = _group(test_db, test_org.id)
        member = test_users[2]
        _group_member(test_db, member.id, group.id, OrganizationRole.CONTRIBUTOR)
        resp = _create(client, member, organization_id=test_org.id, group_id=group.id)
        assert resp.status_code == 403

    def test_inactive_group_refused(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id, is_active=False)
        resp = _create(client, test_users[3], organization_id=test_org.id, group_id=group.id)
        assert resp.status_code == 400

    def test_expiry_in_the_past_refused(self, client, test_users, test_org):
        resp = _create(
            client,
            test_users[3],
            organization_id=test_org.id,
            expires_at=(datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
        )
        assert resp.status_code == 400
        assert resp.json()["detail"]["code"] == "expiry_in_past"

    def test_expiry_less_than_a_day_ahead_refused(self, client, test_users, test_org):
        resp = _create(
            client,
            test_users[3],
            organization_id=test_org.id,
            expires_at=(datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(),
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == {"code": "expiry_too_soon", "min_days": 1}

    def test_expiry_from_a_day_to_years_ahead_accepted(self, client, test_users, test_org):
        for days in (1, 400, 3650):
            resp = _create(
                client, test_users[3], organization_id=test_org.id, expires_at=_future(days=days)
            )
            assert resp.status_code == 201, (days, resp.text)

    def test_link_without_expiry(self, client, test_db, test_users, test_org):
        """No expiry date: the link is listed, looked up and joined as active,
        and says it has no expiry (null) everywhere."""
        link = _create(client, test_users[3], organization_id=test_org.id, expires_at=None)
        assert link.status_code == 201, link.text
        body = link.json()
        assert body["expires_at"] is None
        assert body["status"] == "active"

        omitted = client.post(
            "/api/invite-links",
            json={"organization_id": test_org.id},
            headers=_bearer(test_users[3]),
        )
        assert omitted.status_code == 201, omitted.text
        assert omitted.json()["expires_at"] is None

        listed = client.get(
            f"/api/invite-links?organization_id={test_org.id}", headers=_bearer(test_users[3])
        ).json()
        assert {row["id"]: row["expires_at"] for row in listed}[body["id"]] is None

        public = client.get(f"/api/invite-links/public/{body['token']}")
        assert public.status_code == 200
        assert public.json()["expires_at"] is None

        joiner = _make_user(test_db)
        joined = client.post(
            f"/api/invite-links/public/{body['token']}/join", headers=_bearer(joiner)
        )
        assert joined.status_code == 200, joined.text
        assert joined.json()["status"] == "joined"

    def test_max_uses_must_be_positive(self, client, test_users, test_org):
        resp = _create(client, test_users[3], organization_id=test_org.id, max_uses=0)
        assert resp.status_code == 422


@pytest.mark.integration
class TestListAndRevoke:
    def test_org_admin_lists_links_with_counts(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        joiner = _make_user(test_db)
        assert (
            client.post(
                f"/api/invite-links/public/{link['token']}/join", headers=_bearer(joiner)
            ).status_code
            == 200
        )

        resp = client.get(
            "/api/invite-links",
            params={"organization_id": test_org.id},
            headers=_bearer(test_users[3]),
        )
        assert resp.status_code == 200
        [row] = [r for r in resp.json() if r["id"] == link["id"]]
        assert row["use_count"] == 1
        assert row["joined_count"] == 1
        assert row["pending_count"] == 0
        assert row["token"] == link["token"]

    def test_list_marks_link_of_creator_without_rights_invalid(
        self, client, test_db, test_users, test_org
    ):
        group = _group(test_db, test_org.id)
        admin = test_users[2]
        gm = _group_member(test_db, admin.id, group.id, OrganizationRole.ORG_ADMIN)
        link = _create(client, admin, organization_id=test_org.id, group_id=group.id).json()
        gm.role = OrganizationRole.CONTRIBUTOR
        test_db.commit()

        resp = client.get(
            "/api/invite-links",
            params={"organization_id": test_org.id},
            headers=_bearer(test_users[3]),
        )
        [row] = [r for r in resp.json() if r["id"] == link["id"]]
        # The list never shows a link as working when joins are refused.
        assert row["status"] == "invalid"
        assert row["token"] is None

    def test_non_admin_cannot_list(self, client, test_users, test_org):
        resp = client.get(
            "/api/invite-links",
            params={"organization_id": test_org.id},
            headers=_bearer(test_users[1]),
        )
        assert resp.status_code == 403

    def test_group_admin_lists_only_with_own_group(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        other = _group(test_db, test_org.id)
        admin = test_users[2]
        _group_member(test_db, admin.id, group.id, OrganizationRole.ORG_ADMIN)
        _create(client, test_users[3], organization_id=test_org.id, group_id=group.id)
        _create(client, test_users[3], organization_id=test_org.id)

        resp = client.get(
            "/api/invite-links",
            params={"organization_id": test_org.id, "group_id": group.id},
            headers=_bearer(admin),
        )
        assert resp.status_code == 200
        assert [r["group_id"] for r in resp.json()] == [group.id]

        for params in (
            {"organization_id": test_org.id},
            {"organization_id": test_org.id, "group_id": other.id},
        ):
            resp = client.get("/api/invite-links", params=params, headers=_bearer(admin))
            assert resp.status_code == 403

    def test_revoke_records_who_and_hides_token(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        resp = client.post(
            f"/api/invite-links/{link['id']}/revoke", headers=_bearer(test_users[3])
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "revoked"
        assert body["token"] is None
        row = _link_row(test_db, link["id"])
        assert row.revoked_at is not None
        assert row.revoked_by == test_users[3].id

    def test_non_admin_cannot_revoke(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        resp = client.post(
            f"/api/invite-links/{link['id']}/revoke", headers=_bearer(test_users[1])
        )
        assert resp.status_code == 404
        assert _link_row(test_db, link["id"]).revoked_at is None

    def test_group_admin_revokes_own_group_link(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        admin = test_users[2]
        _group_member(test_db, admin.id, group.id, OrganizationRole.ORG_ADMIN)
        link = _create(client, test_users[3], organization_id=test_org.id, group_id=group.id).json()
        resp = client.post(f"/api/invite-links/{link['id']}/revoke", headers=_bearer(admin))
        assert resp.status_code == 200


@pytest.mark.integration
class TestPublicLookup:
    def test_valid_link_shows_target(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id, name="Lehrstuhl Zivilrecht")
        link = _create(
            client,
            test_users[3],
            organization_id=test_org.id,
            group_id=group.id,
            group_role="CONTRIBUTOR",
        ).json()
        resp = client.get(f"/api/invite-links/public/{link['token']}")
        assert resp.status_code == 200
        body = resp.json()
        assert body["organization_name"] == test_org.display_name
        assert body["group_name"] == "Lehrstuhl Zivilrecht"
        assert body["group_role"] == "CONTRIBUTOR"
        assert "token" not in body

    def test_unknown_token(self, client):
        resp = client.get(f"/api/invite-links/public/{uuid.uuid4().hex}")
        assert resp.status_code == 404
        assert resp.json()["detail"] == {"code": "invite_link_unavailable", "reason": "invalid"}

    def test_expired_link(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        row = _link_row(test_db, link["id"])
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        test_db.commit()
        resp = client.get(f"/api/invite-links/public/{link['token']}")
        assert resp.status_code == 404
        assert resp.json()["detail"] == {"code": "invite_link_unavailable", "reason": "expired"}

    def test_revoked_link(self, client, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        client.post(f"/api/invite-links/{link['id']}/revoke", headers=_bearer(test_users[3]))
        resp = client.get(f"/api/invite-links/public/{link['token']}")
        assert resp.status_code == 404
        assert resp.json()["detail"]["reason"] == "revoked"

    def test_creator_who_lost_rights_invalidates_link(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        membership = _org_membership(test_db, test_users[3].id, test_org.id)
        membership.role = OrganizationRole.ANNOTATOR
        test_db.commit()
        resp = client.get(f"/api/invite-links/public/{link['token']}")
        assert resp.status_code == 404
        # Same answer as an unknown token: nothing about the target.
        assert resp.json()["detail"] == {"code": "invite_link_unavailable", "reason": "invalid"}

    def test_deactivated_group_invalidates_link(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        link = _create(client, test_users[3], organization_id=test_org.id, group_id=group.id).json()
        group.is_active = False
        test_db.commit()
        resp = client.get(f"/api/invite-links/public/{link['token']}")
        assert resp.json()["detail"]["reason"] == "invalid"


@pytest.mark.integration
class TestJoin:
    def _join(self, client, token, user):
        return client.post(f"/api/invite-links/public/{token}/join", headers=_bearer(user))

    def test_outsider_joins_org_with_link_role(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id, role="CONTRIBUTOR").json()
        joiner = _make_user(test_db)

        resp = self._join(client, link["token"], joiner)
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "status": "joined",
            "organization_id": test_org.id,
            "group_id": None,
        }
        membership = _org_membership(test_db, joiner.id, test_org.id)
        assert membership.is_active and membership.role == OrganizationRole.CONTRIBUTOR

        # Audit: who joined through which link.
        redemption = (
            test_db.query(InviteLinkRedemption)
            .filter(InviteLinkRedemption.invite_link_id == link["id"])
            .one()
        )
        assert redemption.user_id == joiner.id
        assert redemption.status == "joined" and redemption.joined_at is not None
        assert _link_row(test_db, link["id"]).use_count == 1

    def test_join_requires_sign_in(self, client, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        resp = client.post(f"/api/invite-links/public/{link['token']}/join")
        assert resp.status_code == 401

    def test_second_join_is_already_member_and_uses_no_place(
        self, client, test_db, test_users, test_org
    ):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        joiner = _make_user(test_db)
        self._join(client, link["token"], joiner)
        resp = self._join(client, link["token"], joiner)
        assert resp.status_code == 200
        assert resp.json()["status"] == "already_member"
        assert _link_row(test_db, link["id"]).use_count == 1

    def test_existing_member_keeps_org_role(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id, role="ORG_ADMIN").json()
        resp = self._join(client, link["token"], test_users[2])
        assert resp.json()["status"] == "already_member"
        assert _org_membership(test_db, test_users[2].id, test_org.id).role == (
            OrganizationRole.ANNOTATOR
        )

    def test_group_link_adds_outsider_to_org_and_group(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        link = _create(
            client,
            test_users[3],
            organization_id=test_org.id,
            group_id=group.id,
            group_role="CONTRIBUTOR",
        ).json()
        joiner = _make_user(test_db)
        resp = self._join(client, link["token"], joiner)
        assert resp.status_code == 200
        assert resp.json()["group_id"] == group.id
        assert _org_membership(test_db, joiner.id, test_org.id).role == OrganizationRole.ANNOTATOR
        assert _group_membership(test_db, joiner.id, group.id).role == OrganizationRole.CONTRIBUTOR

    def test_group_link_adds_existing_org_member_to_group(
        self, client, test_db, test_users, test_org
    ):
        group = _group(test_db, test_org.id)
        link = _create(client, test_users[3], organization_id=test_org.id, group_id=group.id).json()
        resp = self._join(client, link["token"], test_users[1])
        assert resp.json()["status"] == "joined"
        assert _group_membership(test_db, test_users[1].id, group.id) is not None
        assert _org_membership(test_db, test_users[1].id, test_org.id).role == (
            OrganizationRole.CONTRIBUTOR
        )

    def test_max_uses_reached(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id, max_uses=1).json()
        assert self._join(client, link["token"], _make_user(test_db)).status_code == 200
        late = _make_user(test_db)
        resp = self._join(client, link["token"], late)
        assert resp.status_code == 404
        assert resp.json()["detail"]["reason"] == "used_up"
        assert _org_membership(test_db, late.id, test_org.id) is None

    def test_revoked_link_refuses_join(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        client.post(f"/api/invite-links/{link['id']}/revoke", headers=_bearer(test_users[3]))
        joiner = _make_user(test_db)
        resp = self._join(client, link["token"], joiner)
        assert resp.status_code == 404
        assert resp.json()["detail"]["reason"] == "revoked"
        assert _org_membership(test_db, joiner.id, test_org.id) is None

    def test_expired_link_refuses_join(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        row = _link_row(test_db, link["id"])
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        test_db.commit()
        resp = self._join(client, link["token"], _make_user(test_db))
        assert resp.json()["detail"]["reason"] == "expired"

    def test_creator_who_lost_rights_stops_new_joins(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        admin = test_users[2]
        gm = _group_member(test_db, admin.id, group.id, OrganizationRole.ORG_ADMIN)
        link = _create(client, admin, organization_id=test_org.id, group_id=group.id).json()
        gm.role = OrganizationRole.ANNOTATOR
        test_db.commit()

        joiner = _make_user(test_db)
        resp = self._join(client, link["token"], joiner)
        assert resp.status_code == 404
        assert resp.json()["detail"]["reason"] == "invalid"
        assert _org_membership(test_db, joiner.id, test_org.id) is None

    def test_removed_member_is_not_brought_back(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        removed = _make_user(test_db)
        _member(test_db, removed.id, test_org.id, is_active=False)
        resp = self._join(client, link["token"], removed)
        assert resp.status_code == 403
        assert resp.json()["detail"]["code"] == "membership_removed"
        assert _org_membership(test_db, removed.id, test_org.id).is_active is False
        assert _link_row(test_db, link["id"]).use_count == 0


@pytest.mark.integration
class TestSignupThroughLink:
    def _signup(self, client, token, email=None):
        email = email or f"signup-{uuid.uuid4().hex[:8]}@example.com"
        resp = client.post(
            "/api/auth/signup",
            json={
                "username": f"user_{uuid.uuid4().hex[:8]}",
                "email": email,
                "name": "Neue Person",
                "password": "secure123password",
                "legal_expertise_level": "layperson",
                "german_proficiency": "native",
                "invite_link_token": token,
            },
        )
        return resp, email

    def _verify(self, client, test_db, email):
        from auth_module.email_verification import email_verification_service

        test_db.expire_all()
        user = test_db.query(User).filter(User.email == email).one()
        token = email_verification_service.generate_verification_token(user.id, user.email)
        resp = client.post(f"/api/auth/verify-email/{token}")
        assert resp.status_code == 200, resp.text
        return user

    def test_membership_follows_email_confirmation(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        link = _create(
            client,
            test_users[3],
            organization_id=test_org.id,
            group_id=group.id,
            group_role="CONTRIBUTOR",
        ).json()

        resp, email = self._signup(client, link["token"])
        assert resp.status_code == 200, resp.text
        test_db.expire_all()
        user = test_db.query(User).filter(User.email == email).one()
        # Signed up, address not confirmed: no membership yet, place taken.
        assert user.email_verified is False
        assert _org_membership(test_db, user.id, test_org.id) is None
        redemption = (
            test_db.query(InviteLinkRedemption)
            .filter(InviteLinkRedemption.user_id == user.id)
            .one()
        )
        assert redemption.status == "pending"
        assert _link_row(test_db, link["id"]).use_count == 1

        self._verify(client, test_db, email)
        assert _org_membership(test_db, user.id, test_org.id).role == OrganizationRole.ANNOTATOR
        assert _group_membership(test_db, user.id, group.id).role == OrganizationRole.CONTRIBUTOR
        test_db.expire_all()
        redemption = test_db.query(InviteLinkRedemption).filter_by(user_id=user.id).one()
        assert redemption.status == "joined" and redemption.joined_at is not None

    def test_confirmation_page_learns_what_was_joined(self, client, test_db, test_users, test_org):
        from auth_module.email_verification import email_verification_service

        group = _group(test_db, test_org.id, name="Lehrstuhl Bericht")
        link = _create(
            client,
            test_users[3],
            organization_id=test_org.id,
            group_id=group.id,
            group_role="ANNOTATOR",
        ).json()
        resp, email = self._signup(client, link["token"])
        assert resp.status_code == 200, resp.text

        test_db.expire_all()
        user = test_db.query(User).filter(User.email == email).one()
        token = email_verification_service.generate_verification_token(user.id, user.email)
        resp = client.post(f"/api/auth/verify-email-enhanced/{token}")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["success"] is True
        assert body["invite_link_joins"] == [
            {"organization_name": test_org.name, "group_name": "Lehrstuhl Bericht"}
        ]

    def test_confirmation_without_a_link_reports_no_join(self, client, test_db):
        from auth_module.email_verification import email_verification_service

        user = _make_user(test_db, email_verified=False)
        token = email_verification_service.generate_verification_token(user.id, user.email)
        resp = client.post(f"/api/auth/verify-email-enhanced/{token}")
        assert resp.status_code == 200, resp.text
        assert resp.json()["invite_link_joins"] == []

    def test_link_revoked_before_confirmation_joins_nothing(
        self, client, test_db, test_users, test_org
    ):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        resp, email = self._signup(client, link["token"])
        assert resp.status_code == 200
        client.post(f"/api/invite-links/{link['id']}/revoke", headers=_bearer(test_users[3]))

        user = self._verify(client, test_db, email)
        assert _org_membership(test_db, user.id, test_org.id) is None
        test_db.expire_all()
        assert test_db.query(InviteLinkRedemption).filter_by(user_id=user.id).one().status == (
            "rejected"
        )

    def test_unusable_link_refuses_signup_without_creating_account(
        self, client, test_db, test_users, test_org
    ):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        row = _link_row(test_db, link["id"])
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        test_db.commit()

        resp, email = self._signup(client, link["token"])
        assert resp.status_code == 400
        assert resp.json()["detail"] == {"code": "invite_link_unavailable", "reason": "expired"}
        test_db.expire_all()
        assert test_db.query(User).filter(User.email == email).first() is None

    def test_full_link_refuses_signup(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id, max_uses=1).json()
        first, _ = self._signup(client, link["token"])
        assert first.status_code == 200
        second, email = self._signup(client, link["token"])
        assert second.status_code == 400
        assert second.json()["detail"]["reason"] == "used_up"


@pytest.mark.integration
class TestPrivateProjectsStayClosed:
    """Joining an organization or group through a link gives what the
    membership gives, never a private project of that organization."""

    def _project(self, test_db, owner_id, org_id, *, is_private, group_id=None):
        from project_models import Project, ProjectOrganization

        project = Project(
            id=_uid(),
            title=f"Projekt {uuid.uuid4().hex[:6]}",
            created_by=owner_id,
            is_private=is_private,
            kind="exam",
        )
        test_db.add(project)
        test_db.flush()
        test_db.add(
            ProjectOrganization(
                id=_uid(),
                project_id=project.id,
                organization_id=org_id,
                group_id=group_id,
                assigned_by=owner_id,
            )
        )
        test_db.commit()
        return project

    @pytest.mark.parametrize("with_group", [False, True])
    def test_link_member_gets_no_private_project(
        self, client, test_db, test_users, test_org, with_group
    ):
        from services.project_access import (
            check_project_accessible,
            get_project_access_tier,
        )

        group = _group(test_db, test_org.id) if with_group else None
        owner = test_users[1]
        private = self._project(
            test_db, owner.id, test_org.id, is_private=True,
            group_id=group.id if group else None,
        )
        open_project = self._project(
            test_db, owner.id, test_org.id, is_private=False,
            group_id=group.id if group else None,
        )
        body = {"organization_id": test_org.id}
        if group:
            body.update(group_id=group.id, group_role="CONTRIBUTOR")
        link = _create(client, test_users[3], **body).json()
        joiner = _make_user(test_db)
        assert (
            client.post(
                f"/api/invite-links/public/{link['token']}/join", headers=_bearer(joiner)
            ).json()["status"]
            == "joined"
        )

        test_db.expire_all()
        assert get_project_access_tier(test_db, joiner, private.id) is None
        assert not check_project_accessible(test_db, joiner, private.id)
        # Sanity: the membership itself reaches the org's open exam (an
        # annotator at the participant tier, a group contributor fully).
        assert get_project_access_tier(test_db, joiner, open_project.id) is not None


@pytest.mark.integration
class TestExistingAccounts:
    """A person who is already on the platform extends their account: no
    second account, memberships elsewhere untouched, existing roles in the
    link's own organization and group never lowered or replaced."""

    def _other_org(self, test_db):
        from models import Organization

        org = Organization(
            id=_uid(),
            name=f"Andere Org {uuid.uuid4().hex[:6]}",
            display_name="Andere Org",
            slug=f"andere-{uuid.uuid4().hex[:8]}",
        )
        test_db.add(org)
        test_db.commit()
        return org

    @pytest.mark.parametrize("with_group", [False, True])
    def test_memberships_elsewhere_are_kept(self, client, test_db, test_users, test_org, with_group):
        other = self._other_org(test_db)
        other_group = _group(test_db, other.id)
        person = _make_user(test_db)
        _member(test_db, person.id, other.id, role=OrganizationRole.ORG_ADMIN)
        _group_member(test_db, person.id, other_group.id, OrganizationRole.CONTRIBUTOR)

        body = {"organization_id": test_org.id}
        target_group = None
        if with_group:
            target_group = _group(test_db, test_org.id)
            body.update(group_id=target_group.id, group_role="ANNOTATOR")
        link = _create(client, test_users[3], **body).json()
        resp = client.post(
            f"/api/invite-links/public/{link['token']}/join", headers=_bearer(person)
        )
        assert resp.json()["status"] == "joined"

        test_db.expire_all()
        assert _org_membership(test_db, person.id, other.id).role == OrganizationRole.ORG_ADMIN
        assert _group_membership(test_db, person.id, other_group.id).role == (
            OrganizationRole.CONTRIBUTOR
        )
        assert _org_membership(test_db, person.id, test_org.id).role == OrganizationRole.ANNOTATOR
        if target_group:
            assert _group_membership(test_db, person.id, target_group.id) is not None
        assert test_db.query(User).filter(User.email == person.email).count() == 1

    def test_existing_group_role_is_never_lowered_or_raised(
        self, client, test_db, test_users, test_org
    ):
        group = _group(test_db, test_org.id)
        high = test_users[1]  # org CONTRIBUTOR
        low = test_users[2]  # org ANNOTATOR
        _group_member(test_db, high.id, group.id, OrganizationRole.ORG_ADMIN)
        _group_member(test_db, low.id, group.id, OrganizationRole.ANNOTATOR)
        link = _create(
            client,
            test_users[3],
            organization_id=test_org.id,
            group_id=group.id,
            group_role="CONTRIBUTOR",
            role="CONTRIBUTOR",
        ).json()

        for person in (high, low):
            resp = client.post(
                f"/api/invite-links/public/{link['token']}/join", headers=_bearer(person)
            )
            assert resp.json()["status"] == "already_member"

        assert _group_membership(test_db, high.id, group.id).role == OrganizationRole.ORG_ADMIN
        assert _group_membership(test_db, low.id, group.id).role == OrganizationRole.ANNOTATOR
        assert _org_membership(test_db, low.id, test_org.id).role == OrganizationRole.ANNOTATOR
        assert _link_row(test_db, link["id"]).use_count == 0

    def test_signup_with_registered_address_creates_no_second_account(
        self, client, test_db, test_users, test_org
    ):
        existing = _make_user(test_db)
        link = _create(client, test_users[3], organization_id=test_org.id).json()

        resp = client.post(
            "/api/auth/signup",
            json={
                "username": f"user_{uuid.uuid4().hex[:8]}",
                "email": existing.email.upper(),
                "name": "Zweites Konto",
                "password": "secure123password",
                "legal_expertise_level": "layperson",
                "german_proficiency": "native",
                "invite_link_token": link["token"],
            },
        )
        assert resp.status_code == 400
        assert "already registered" in resp.json()["detail"]
        test_db.expire_all()
        assert (
            test_db.query(User).filter(User.email == existing.email.lower()).count() == 1
        )
        assert test_db.query(InviteLinkRedemption).filter_by(invite_link_id=link["id"]).count() == 0
        assert _link_row(test_db, link["id"]).use_count == 0

        # Signing in with the existing account and joining extends it.
        resp = client.post(
            f"/api/invite-links/public/{link['token']}/join", headers=_bearer(existing)
        )
        assert resp.json()["status"] == "joined"
        assert _org_membership(test_db, existing.id, test_org.id) is not None


@pytest.mark.integration
class TestRateLimits:
    """The public endpoints count per client address and per token, the
    join endpoint also per account (real limiter on fakeredis, TESTING
    bypass off)."""

    @pytest.fixture
    def limiter(self, monkeypatch):
        import fakeredis

        from services import rate_limiter as rl

        monkeypatch.setenv("TESTING", "false")
        monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
        fake = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
        monkeypatch.setattr(rl.rate_limiter, "redis_client", fake)
        return fake

    def _link(self, client, test_users, test_org):
        # Created before the limiter is switched on by the tests below.
        return _create(client, test_users[3], organization_id=test_org.id).json()

    def test_lookup_limited_per_address(self, client, test_users, test_org, monkeypatch, request):
        link = self._link(client, test_users, test_org)
        request.getfixturevalue("limiter")
        monkeypatch.setenv("AUTH_IP_LIMIT_INVITE_LINK_LOOKUP", "2")
        headers = {"X-Forwarded-For": "198.51.100.7"}
        url = f"/api/invite-links/public/{link['token']}"
        assert client.get(url, headers=headers).status_code == 200
        assert client.get(url, headers=headers).status_code == 200
        resp = client.get(url, headers=headers)
        assert resp.status_code == 429
        assert resp.json()["detail"]["code"] == "rate_limited"
        # Another address has its own bucket.
        assert client.get(url, headers={"X-Forwarded-For": "198.51.100.8"}).status_code == 200

    def test_lookup_limited_per_token(self, client, test_users, test_org, monkeypatch, request):
        from services import auth_rate_limit

        link = self._link(client, test_users, test_org)
        request.getfixturevalue("limiter")
        monkeypatch.setattr(auth_rate_limit, "INVITE_LINK_TOKEN_LOOKUP_LIMIT", (2, 3600))
        url = f"/api/invite-links/public/{link['token']}"
        for i in range(2):
            assert client.get(url, headers={"X-Forwarded-For": f"203.0.113.{i}"}).status_code == 200
        resp = client.get(url, headers={"X-Forwarded-For": "203.0.113.9"})
        assert resp.status_code == 429

    def test_alias_spellings_share_one_bucket(
        self, client, test_users, test_org, monkeypatch, request
    ):
        from services import auth_rate_limit

        alias = f"probe-{uuid.uuid4().hex[:8]}"
        _create(client, test_users[3], organization_id=test_org.id, alias=alias)
        request.getfixturevalue("limiter")
        monkeypatch.setattr(auth_rate_limit, "INVITE_LINK_TOKEN_LOOKUP_LIMIT", (2, 3600))
        spellings = [alias, alias.upper(), alias.capitalize()]
        for i, spelling in enumerate(spellings[:2]):
            resp = client.get(
                f"/api/invite-links/public/{spelling}",
                headers={"X-Forwarded-For": f"203.0.113.{20 + i}"},
            )
            assert resp.status_code == 200
        resp = client.get(
            f"/api/invite-links/public/{spellings[2]}",
            headers={"X-Forwarded-For": "203.0.113.29"},
        )
        assert resp.status_code == 429

    def test_join_limited_per_account(self, client, test_db, test_users, test_org, monkeypatch, request):
        from services import auth_rate_limit

        link = self._link(client, test_users, test_org)
        joiner = _make_user(test_db)
        request.getfixturevalue("limiter")
        monkeypatch.setattr(auth_rate_limit, "INVITE_LINK_USER_JOIN_LIMIT", (1, 3600))
        url = f"/api/invite-links/public/{link['token']}/join"
        assert client.post(url, headers=_bearer(joiner)).status_code == 200
        resp = client.post(url, headers=_bearer(joiner))
        assert resp.status_code == 429

    def test_join_fails_closed_without_redis(self, client, test_db, test_users, test_org, monkeypatch):
        from unittest.mock import Mock

        from services import rate_limiter as rl

        link = self._link(client, test_users, test_org)
        joiner = _make_user(test_db)
        monkeypatch.setenv("TESTING", "false")
        monkeypatch.setattr(rl.rate_limiter, "redis_client", None)
        monkeypatch.setattr(rl.redis, "from_url", Mock(side_effect=ConnectionError("down")))
        resp = client.post(
            f"/api/invite-links/public/{link['token']}/join",
            headers={**_bearer(joiner), "X-Forwarded-For": "198.51.100.7"},
        )
        assert resp.status_code == 503
        assert _org_membership(test_db, joiner.id, test_org.id) is None


@pytest.mark.integration
class TestSignupAvailability:
    """The registration form's first page asks whether the username or the
    address already has an account."""

    def test_reports_a_taken_address_ignoring_case(self, client, test_db):
        user = _make_user(test_db, email=f"Taken-{uuid.uuid4().hex[:6]}@Example.com")
        resp = client.post(
            "/api/auth/signup/check",
            json={"email": user.email.lower(), "username": f"free_{uuid.uuid4().hex[:6]}"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"username_taken": False, "email_taken": True}

    def test_reports_a_taken_username(self, client, test_db):
        user = _make_user(test_db)
        resp = client.post("/api/auth/signup/check", json={"username": user.username})
        assert resp.json() == {"username_taken": True, "email_taken": False}

    def test_free_and_empty_values_are_not_taken(self, client):
        resp = client.post(
            "/api/auth/signup/check",
            json={"email": f"free-{uuid.uuid4().hex[:8]}@example.com", "username": ""},
        )
        assert resp.json() == {"username_taken": False, "email_taken": False}
        assert client.post("/api/auth/signup/check", json={}).json() == {
            "username_taken": False,
            "email_taken": False,
        }

    @staticmethod
    def _limit_signups_to(monkeypatch, limit):
        import fakeredis

        from services import rate_limiter as rl

        monkeypatch.setenv("TESTING", "false")
        monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
        monkeypatch.setattr(
            rl.rate_limiter,
            "redis_client",
            fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True),
        )
        monkeypatch.setenv("AUTH_IP_LIMIT_SIGNUP", str(limit))

    @staticmethod
    def _signup(client, test_db, headers):
        taken = _make_user(test_db)
        return client.post(
            "/api/auth/signup",
            json={
                "username": f"user_{uuid.uuid4().hex[:8]}",
                "email": taken.email,
                "name": "Neue Person",
                "password": "secure123password",
                "legal_expertise_level": "layperson",
                "german_proficiency": "native",
            },
            headers=headers,
        )

    def test_limited_per_address(self, client, monkeypatch):
        self._limit_signups_to(monkeypatch, 1)
        headers = {"X-Forwarded-For": "198.51.100.21"}
        body = {"email": "someone@example.com"}
        assert client.post("/api/auth/signup/check", json=body, headers=headers).status_code == 200
        resp = client.post("/api/auth/signup/check", json=body, headers=headers)
        assert resp.status_code == 429
        assert resp.json()["detail"]["code"] == "rate_limited"

    def test_check_refused_once_signups_used_the_address_limit(
        self, client, test_db, monkeypatch
    ):
        self._limit_signups_to(monkeypatch, 2)
        headers = {"X-Forwarded-For": "198.51.100.22"}
        assert self._signup(client, test_db, headers).status_code == 400
        assert self._signup(client, test_db, headers).status_code == 400
        resp = client.post(
            "/api/auth/signup/check", json={"email": "someone@example.com"}, headers=headers
        )
        assert resp.status_code == 429
        assert resp.json()["detail"]["code"] == "rate_limited"

    def test_signup_refused_once_checks_used_the_address_limit(
        self, client, test_db, monkeypatch
    ):
        self._limit_signups_to(monkeypatch, 2)
        headers = {"X-Forwarded-For": "198.51.100.23"}
        body = {"email": "someone@example.com"}
        assert client.post("/api/auth/signup/check", json=body, headers=headers).status_code == 200
        assert client.post("/api/auth/signup/check", json=body, headers=headers).status_code == 200
        resp = self._signup(client, test_db, headers)
        assert resp.status_code == 429
        assert resp.json()["detail"]["code"] == "rate_limited"

    def test_check_and_signup_draw_down_one_limit(self, client, test_db, monkeypatch):
        self._limit_signups_to(monkeypatch, 2)
        headers = {"X-Forwarded-For": "198.51.100.24"}
        body = {"email": "someone@example.com"}
        assert client.post("/api/auth/signup/check", json=body, headers=headers).status_code == 200
        assert self._signup(client, test_db, headers).status_code == 400
        assert client.post("/api/auth/signup/check", json=body, headers=headers).status_code == 429
        assert self._signup(client, test_db, headers).status_code == 429


def _alias(prefix="kurs") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _set_alias(client, user, link_id, alias):
    return client.patch(
        f"/api/invite-links/{link_id}", json={"alias": alias}, headers=_bearer(user)
    )


def _lookup(client, key):
    return client.get(f"/api/invite-links/public/{key}")


@pytest.mark.integration
class TestAlias:
    """An alias is a second, human-readable key for the same link: the same
    row, the same rules, the same answers, and it ends with the link."""

    def test_create_with_alias_resolves_like_the_token(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id, name="Probeklausur")
        alias = _alias("probe")
        resp = _create(
            client,
            test_users[3],
            organization_id=test_org.id,
            group_id=group.id,
            group_role="ANNOTATOR",
            alias=f" {alias} ",
        )
        assert resp.status_code == 201, resp.text
        link = resp.json()
        assert link["alias"] == alias
        assert _link_row(test_db, link["id"]).alias == alias

        by_token = _lookup(client, link["token"])
        by_alias = _lookup(client, alias)
        assert by_alias.status_code == by_token.status_code == 200
        # Nothing beyond what the token lookup returns: no token, no alias,
        # no id, the very same fields and values.
        assert by_alias.json() == by_token.json()
        assert set(by_alias.json()) == {
            "organization_name",
            "group_name",
            "role",
            "group_role",
            "expires_at",
        }
        # Typed from a flyer in capitals, it still opens the link.
        assert _lookup(client, alias.upper()).json() == by_token.json()

    def test_unknown_alias_reads_as_an_unknown_token(self, client):
        resp = _lookup(client, _alias("nirgends"))
        assert resp.status_code == 404
        assert resp.json()["detail"] == {"code": "invite_link_unavailable", "reason": "invalid"}

    def test_link_without_alias_is_only_reachable_by_token(self, client, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        assert link["alias"] is None
        assert _lookup(client, link["token"]).status_code == 200

    def test_join_by_alias_counts_on_the_same_link(self, client, test_db, test_users, test_org):
        alias = _alias()
        link = _create(
            client, test_users[3], organization_id=test_org.id, role="CONTRIBUTOR", alias=alias
        ).json()
        joiner = _make_user(test_db)
        resp = client.post(f"/api/invite-links/public/{alias}/join", headers=_bearer(joiner))
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "joined"
        assert _org_membership(test_db, joiner.id, test_org.id).role == OrganizationRole.CONTRIBUTOR
        assert _link_row(test_db, link["id"]).use_count == 1
        # One person, one use, whichever key they come back with.
        again = client.post(
            f"/api/invite-links/public/{link['token']}/join", headers=_bearer(joiner)
        )
        assert again.json()["status"] == "already_member"
        assert _link_row(test_db, link["id"]).use_count == 1

    def test_use_cap_applies_to_alias_and_token_together(
        self, client, test_db, test_users, test_org
    ):
        alias = _alias()
        link = _create(
            client, test_users[3], organization_id=test_org.id, max_uses=1, alias=alias
        ).json()
        first = client.post(
            f"/api/invite-links/public/{link['token']}/join", headers=_bearer(_make_user(test_db))
        )
        assert first.status_code == 200
        second = client.post(
            f"/api/invite-links/public/{alias}/join", headers=_bearer(_make_user(test_db))
        )
        assert second.status_code == 404
        assert second.json()["detail"]["reason"] == "used_up"

    def test_signup_by_alias_joins_after_confirmation(self, client, test_db, test_users, test_org):
        alias = _alias()
        link = _create(client, test_users[3], organization_id=test_org.id, alias=alias).json()
        signup = TestSignupThroughLink()
        resp, email = signup._signup(client, alias)
        assert resp.status_code == 200, resp.text
        assert _link_row(test_db, link["id"]).use_count == 1
        user = signup._verify(client, test_db, email)
        assert _org_membership(test_db, user.id, test_org.id).role == OrganizationRole.ANNOTATOR

    @pytest.mark.parametrize(
        "alias",
        ["ab", "Kurs-A", "kurs_a", "kurs a", "-kurs", "kurs-", "kurs--a", "kürs", "k" * 41, "a/b"],
    )
    def test_malformed_alias_refused(self, client, test_db, test_users, test_org, alias):
        before = test_db.query(InviteLink).count()
        resp = _create(client, test_users[3], organization_id=test_org.id, alias=alias)
        assert resp.status_code == 400, resp.text
        assert resp.json()["detail"] == {"code": "invite_link_alias_invalid"}
        test_db.expire_all()
        assert test_db.query(InviteLink).count() == before

    @pytest.mark.parametrize("alias", ["join", "admin", "api", "new"])
    def test_reserved_alias_refused(self, client, test_users, test_org, alias):
        resp = _create(client, test_users[3], organization_id=test_org.id, alias=alias)
        assert resp.status_code == 400
        assert resp.json()["detail"] == {"code": "invite_link_alias_reserved"}

    def test_empty_alias_means_none(self, client, test_users, test_org):
        resp = _create(client, test_users[3], organization_id=test_org.id, alias="  ")
        assert resp.status_code == 201
        assert resp.json()["alias"] is None

    def test_alias_unique_among_active_links(self, client, test_db, test_org, test_users):
        alias = _alias()
        first = _create(client, test_users[3], organization_id=test_org.id, alias=alias)
        assert first.status_code == 201
        before = test_db.query(InviteLink).count()
        second = _create(client, test_users[3], organization_id=test_org.id, alias=alias)
        assert second.status_code == 409
        assert second.json()["detail"] == {"code": "invite_link_alias_taken"}
        test_db.expire_all()
        assert test_db.query(InviteLink).count() == before
        # Also when set on an existing link.
        other = _create(client, test_users[3], organization_id=test_org.id).json()
        resp = _set_alias(client, test_users[3], other["id"], alias)
        assert resp.status_code == 409
        assert _link_row(test_db, other["id"]).alias is None

    def test_alias_of_a_link_that_lost_its_creators_rights_stays_taken(
        self, client, test_db, test_users, test_org
    ):
        # Not ended (it works again once the rights come back), so it keeps
        # its alias; its managers revoke it to free the alias.
        alias = _alias()
        _create(client, test_users[3], organization_id=test_org.id, alias=alias)
        membership = _org_membership(test_db, test_users[3].id, test_org.id)
        membership.role = OrganizationRole.ANNOTATOR
        test_db.commit()
        assert _lookup(client, alias).json()["detail"]["reason"] == "invalid"
        resp = _create(client, test_users[0], organization_id=test_org.id, alias=alias)
        assert resp.status_code == 409

    def test_revoked_link_alias_stops_working_and_can_be_reused(
        self, client, test_db, test_users, test_org
    ):
        alias = _alias()
        old = _create(client, test_users[3], organization_id=test_org.id, alias=alias).json()
        client.post(f"/api/invite-links/{old['id']}/revoke", headers=_bearer(test_users[3]))

        resp = _lookup(client, alias)
        assert resp.status_code == 404
        assert resp.json()["detail"] == {"code": "invite_link_unavailable", "reason": "revoked"}
        joiner = _make_user(test_db)
        join = client.post(f"/api/invite-links/public/{alias}/join", headers=_bearer(joiner))
        assert join.status_code == 404
        assert _org_membership(test_db, joiner.id, test_org.id) is None

        new = _create(
            client, test_users[3], organization_id=test_org.id, role="CONTRIBUTOR", alias=alias
        )
        assert new.status_code == 201, new.text
        resp = _lookup(client, alias)
        assert resp.status_code == 200
        assert resp.json() == _lookup(client, new.json()["token"]).json()
        assert resp.json()["role"] == "CONTRIBUTOR"
        # The revoked link keeps its alias as a record; its token stays dead.
        assert _link_row(test_db, old["id"]).alias == alias
        assert _lookup(client, old["token"]).json()["detail"]["reason"] == "revoked"

    def test_expired_link_alias_stops_working_and_can_be_reused(
        self, client, test_db, test_users, test_org
    ):
        alias = _alias()
        old = _create(client, test_users[3], organization_id=test_org.id, alias=alias).json()
        row = _link_row(test_db, old["id"])
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        test_db.commit()

        resp = _lookup(client, alias)
        assert resp.status_code == 404
        assert resp.json()["detail"] == {"code": "invite_link_unavailable", "reason": "expired"}
        joiner = _make_user(test_db)
        join = client.post(f"/api/invite-links/public/{alias}/join", headers=_bearer(joiner))
        assert join.status_code == 404
        assert join.json()["detail"]["reason"] == "expired"

        new = _create(client, test_users[3], organization_id=test_org.id, alias=alias)
        assert new.status_code == 201, new.text
        assert _lookup(client, alias).json() == _lookup(client, new.json()["token"]).json()
        # The ended link gave the alias up.
        assert _link_row(test_db, old["id"]).alias is None

    def test_used_up_link_alias_can_be_reused(self, client, test_db, test_users, test_org):
        alias = _alias()
        old = _create(
            client, test_users[3], organization_id=test_org.id, max_uses=1, alias=alias
        ).json()
        client.post(
            f"/api/invite-links/public/{alias}/join", headers=_bearer(_make_user(test_db))
        )
        new = _create(client, test_users[3], organization_id=test_org.id)
        resp = _set_alias(client, test_users[3], new.json()["id"], alias)
        assert resp.status_code == 200, resp.text
        assert resp.json()["alias"] == alias
        assert _link_row(test_db, old["id"]).alias is None

    def test_manager_sets_alias_on_an_existing_link(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        alias = _alias("probeklausur")
        resp = _set_alias(client, test_users[3], link["id"], alias)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["alias"] == alias
        # The link itself is unchanged: same token, roles, expiry and cap.
        for field in ("token", "role", "group_id", "group_role", "expires_at", "max_uses"):
            assert body[field] == link[field]
        assert _lookup(client, alias).json() == _lookup(client, link["token"]).json()
        listed = client.get(
            f"/api/invite-links?organization_id={test_org.id}", headers=_bearer(test_users[3])
        ).json()
        assert next(row for row in listed if row["id"] == link["id"])["alias"] == alias

        # Renamed: the old alias stops working at once.
        renamed = _alias("probeklausur")
        assert _set_alias(client, test_users[3], link["id"], renamed).status_code == 200
        assert _lookup(client, alias).json()["detail"]["reason"] == "invalid"
        assert _lookup(client, renamed).status_code == 200

        # Removed: only the token opens the link again.
        resp = _set_alias(client, test_users[3], link["id"], None)
        assert resp.status_code == 200
        assert resp.json()["alias"] is None
        assert _lookup(client, renamed).json()["detail"]["reason"] == "invalid"
        assert _lookup(client, link["token"]).status_code == 200

    @pytest.mark.parametrize("index", [1, 2])
    def test_non_managers_cannot_set_alias(self, client, test_db, test_users, test_org, index):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        resp = _set_alias(client, test_users[index], link["id"], _alias())
        assert resp.status_code == 404
        assert _link_row(test_db, link["id"]).alias is None

    def test_outsider_cannot_set_alias(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        resp = _set_alias(client, _make_user(test_db), link["id"], _alias())
        assert resp.status_code == 404

    def test_group_admin_sets_alias_on_own_group_link(self, client, test_db, test_users, test_org):
        group = _group(test_db, test_org.id)
        admin = test_users[2]
        _group_member(test_db, admin.id, group.id, OrganizationRole.ORG_ADMIN)
        link = _create(client, test_users[3], organization_id=test_org.id, group_id=group.id).json()
        alias = _alias()
        resp = _set_alias(client, admin, link["id"], alias)
        assert resp.status_code == 200, resp.text
        assert resp.json()["alias"] == alias

    def test_ended_link_takes_no_new_alias(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        client.post(f"/api/invite-links/{link['id']}/revoke", headers=_bearer(test_users[3]))
        resp = _set_alias(client, test_users[3], link["id"], _alias())
        assert resp.status_code == 409
        assert resp.json()["detail"] == {"code": "invite_link_ended"}

    def test_update_refuses_malformed_and_reserved_alias(self, client, test_db, test_users, test_org):
        link = _create(client, test_users[3], organization_id=test_org.id).json()
        bad = _set_alias(client, test_users[3], link["id"], "Kurs A")
        assert bad.status_code == 400
        assert bad.json()["detail"] == {"code": "invite_link_alias_invalid"}
        reserved = _set_alias(client, test_users[3], link["id"], "login")
        assert reserved.status_code == 400
        assert reserved.json()["detail"] == {"code": "invite_link_alias_reserved"}
        assert _link_row(test_db, link["id"]).alias is None

    def test_unusable_alias_answers_exactly_like_its_token(
        self, client, test_db, test_users, test_org
    ):
        alias = _alias()
        link = _create(client, test_users[3], organization_id=test_org.id, alias=alias).json()
        membership = _org_membership(test_db, test_users[3].id, test_org.id)
        membership.role = OrganizationRole.ANNOTATOR
        test_db.commit()
        by_alias = _lookup(client, alias)
        by_token = _lookup(client, link["token"])
        assert by_alias.status_code == by_token.status_code == 404
        assert by_alias.json() == by_token.json()
