"""sendOnboardingInvite over GraphQL, exactly as the mobile app's Invite Staff screen sends it.

The schema uses snake_case_fallback_resolvers, so the resolver's dict must use snake_case keys;
a camelCase "inviteId" key came back null and the whole reply failed with
"Cannot return null for non-nullable field InviteResult.inviteId" although the employee had
already been created.
"""
from extensions import db
from models import AppUser, Employment, OnboardingInvite

MUTATION = """
mutation SendOnboardingInvite($email: String!, $locationId: Int!, $position: String) {
  sendOnboardingInvite(email: $email, locationId: $locationId, position: $position) {
    inviteId
    email
    emailSent
    tempPassword
  }
}
"""


def _invite(client, world, email, location_id, position="Barista"):
    return client.post("/graphql", headers=world.headers(world.owner_a), json={
        "query": MUTATION,
        "variables": {"email": email, "locationId": location_id, "position": position},
    })


def test_invite_returns_the_invite_id_and_creates_the_employee(app, client, world):
    r = _invite(client, world, "New.Person@Example.test", world.loc_a)
    body = r.get_json()
    assert r.status_code == 200 and "errors" not in body, body
    result = body["data"]["sendOnboardingInvite"]
    assert result["email"] == "new.person@example.test"
    with app.app_context():
        invite = db.session.get(OnboardingInvite, result["inviteId"])
        assert invite and invite.location_id == world.loc_a
        user = AppUser.query.filter_by(user_email="new.person@example.test").one()
        assert Employment.query.filter_by(user_id=user.user_id, location_id=world.loc_a,
                                          status="active").count() == 1


def test_owner_can_invite_to_another_store_of_the_company(app, client, world):
    # The owner's employment at the second store is what allows inviting there.
    with app.app_context():
        owner_role = world._role(world.loc_a2, "Owner")
        db.session.add(Employment(user_id=world.owner_a, comp_id=world.comp_a,
                                  location_id=world.loc_a2, role_id=owner_role, status="active"))
        db.session.commit()
    r = _invite(client, world, "second.store@example.test", world.loc_a2)
    body = r.get_json()
    assert "errors" not in body, body
    with app.app_context():
        user = AppUser.query.filter_by(user_email="second.store@example.test").one()
        assert {e.location_id for e in user.employments} == {world.loc_a2}


def test_inviting_the_same_email_twice_says_so(client, world):
    assert "errors" not in _invite(client, world, "twice@example.test", world.loc_a).get_json()
    body = _invite(client, world, "twice@example.test", world.loc_a).get_json()
    assert "already been sent" in body["errors"][0]["message"]


def test_with_email_off_the_manager_gets_the_temporary_password(app, client, world):
    result = _invite(client, world, "temp.pass@example.test", world.loc_a).get_json()["data"]["sendOnboardingInvite"]
    assert result["emailSent"] is False and result["tempPassword"]
    # it is the employee's real password: they can sign in with it
    r = client.post("/auth/login", json={"email": "temp.pass@example.test", "password": result["tempPassword"]})
    assert r.status_code == 200


def test_when_the_email_goes_out_no_password_comes_back(app, client, world, monkeypatch):
    from services.onboarding_service import OnboardingService
    monkeypatch.setattr(OnboardingService, "_send_credentials", staticmethod(lambda **_kw: True))
    result = _invite(client, world, "mailed@example.test", world.loc_a).get_json()["data"]["sendOnboardingInvite"]
    assert result["emailSent"] is True and result["tempPassword"] is None


def test_a_manager_cannot_invite_a_general_manager_over_graphql(app, client, world):
    body = client.post("/graphql", headers=world.headers(world.manager_a), json={
        "query": MUTATION,
        "variables": {"email": "gm@example.test", "locationId": world.loc_a, "position": "General Manager"},
    }).get_json()
    assert "Only an owner" in body["errors"][0]["message"]
    with app.app_context():
        assert not AppUser.query.filter_by(user_email="gm@example.test").first()
