# tests/test_kiosk.py
"""Personal clock-in PINs and the punch-in tablet."""
from datetime import datetime, timedelta, timezone

from extensions import db
from models import Company, Employment, KioskDevice, TimeEntry


def set_pin(client, world, uid, pin="4827", confirm=None):
    return client.put("/kiosk/pin", headers=world.headers(uid), json={"pin": pin, "confirm": confirm or pin})


def tablet(client, world, who=None, loc=None):
    res = client.post("/kiosk/devices", headers=world.headers(who or world.manager_a),
                      json={"location_id": loc or world.loc_a, "name": "Front counter"})
    assert res.status_code == 201, res.get_json()
    return res.get_json()["token"]


def punch(client, token, pin, action="auto"):
    return client.post("/kiosk/punch", headers={"X-Kiosk-Token": token}, json={"pin": pin, "action": action})


def shift_now(world, uid, minutes_from_now=5, hours=8, loc=None):
    start = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=minutes_from_now)
    return world.shift(loc or world.loc_a, start, hours=hours, assign=[uid], status="published")


# ── PIN ──────────────────────────────────────────────────────────────────────
def test_create_and_change_pin_stored_hashed(app, client, world):
    res = set_pin(client, world, world.staff_a)
    assert res.status_code == 200 and res.get_json()["is_set"] is True
    with app.app_context():
        h = Employment.query.filter_by(user_id=world.staff_a).first().kiosk_pin_hash
    assert h and "4827" not in h and len(h) == 64
    assert set_pin(client, world, world.staff_a, "5928").status_code == 200
    with app.app_context():
        assert Employment.query.filter_by(user_id=world.staff_a).first().kiosk_pin_hash != h


def test_pin_rules(client, world):
    assert set_pin(client, world, world.staff_a, "123").status_code == 400
    assert set_pin(client, world, world.staff_a, "12a4").status_code == 400
    assert set_pin(client, world, world.staff_a, "4827", "4828").status_code == 400
    assert set_pin(client, world, world.staff_a, "1234").status_code == 400  # too easy
    assert set_pin(client, world, world.staff_a, "4827").status_code == 200
    taken = set_pin(client, world, world.staff_a2, "4827")
    assert taken.status_code == 400 and "isn't available" in taken.get_json()["error"]
    assert "Sam" not in taken.get_json()["error"]  # never says whose
    # The same PIN is fine in another company.
    assert set_pin(client, world, world.owner_b, "4827").status_code == 200


def test_pin_never_exposed_to_managers(app, client, world):
    set_pin(client, world, world.staff_a)
    for path in (f"/admin/staff/{world.staff_a}/profile", f"/admin/staff?location_id={world.loc_a}"):
        body = client.get(path, headers=world.headers(world.manager_a)).get_data(as_text=True)
        assert "4827" not in body and "kiosk_pin_hash" not in body


def test_manager_resets_pin(app, client, world):
    set_pin(client, world, world.staff_a)
    assert client.delete(f"/kiosk/pin/{world.staff_a}", headers=world.headers(world.staff_a2)).status_code == 403
    assert client.delete(f"/kiosk/pin/{world.staff_a}", headers=world.headers(world.owner_b)).status_code == 404
    assert client.delete(f"/kiosk/pin/{world.staff_a}", headers=world.headers(world.manager_a)).status_code == 200
    assert client.get("/kiosk/pin", headers=world.headers(world.staff_a)).get_json()["is_set"] is False


# ── tablet ───────────────────────────────────────────────────────────────────
def test_only_managers_set_up_tablets(client, world):
    assert client.post("/kiosk/devices", headers=world.headers(world.staff_a), json={"location_id": world.loc_a}).status_code == 403
    assert client.post("/kiosk/devices", headers=world.headers(world.owner_b), json={"location_id": world.loc_a}).status_code == 403
    token = tablet(client, world)
    assert client.get("/kiosk/session", headers={"X-Kiosk-Token": token}).get_json()["location"] == "Downtown"
    assert client.get("/kiosk/session", headers={"X-Kiosk-Token": "nope"}).status_code == 401


def test_successful_clock_in_then_choose_then_out(app, client, world):
    shift_now(world, world.staff_a, minutes_from_now=-5, hours=0.25)
    set_pin(client, world, world.staff_a)
    token = tablet(client, world)
    res = punch(client, token, "4827")
    assert res.status_code == 200, res.get_json()
    body = res.get_json()
    assert body["status"] == "clocked_in" and body["first_name"] == "Sam" and body["shift"]["start"]
    # Nothing personal beyond the first name on a shared screen; "time" is the punch time.
    assert set(body) == {"status", "first_name", "shift", "time"}
    with app.app_context():
        e = TimeEntry.query.filter_by(user_id=world.staff_a).first()
        assert e and e.shift_id and e.clock_out is None
    # Second punch: choose break or clock out.
    res = punch(client, token, "4827")
    assert res.get_json() == {"status": "choose", "first_name": "Sam", "options": ["break_start", "clock_out"]}
    assert punch(client, token, "4827", "break_start").get_json()["status"] == "break_started"
    assert punch(client, token, "4827").get_json()["status"] == "break_ended"  # auto ends the break
    # 15-minute shift: inside the clock-out window.
    assert punch(client, token, "4827", "clock_out").get_json()["status"] == "clocked_out"


def test_invalid_pin_generic_and_lockout(app, client, world):
    shift_now(world, world.staff_a)
    set_pin(client, world, world.staff_a)
    token = tablet(client, world)
    for _ in range(4):
        res = punch(client, token, "9581")
        assert res.status_code == 400 and res.get_json() == {"error": "Invalid PIN.", "code": "INVALID_PIN"}
    assert punch(client, token, "9581").status_code == 400  # 5th wrong → locks
    res = punch(client, token, "4827")  # even the right PIN waits now
    assert res.status_code == 423
    with app.app_context():
        assert KioskDevice.query.first().locked_until is not None


def test_inactive_and_other_location_and_company_get_invalid_pin(app, client, world):
    set_pin(client, world, world.staff_a)
    set_pin(client, world, world.owner_b, "4827")
    token = tablet(client, world)
    # Inactive employee: same generic answer.
    with app.app_context():
        Employment.query.filter_by(user_id=world.staff_a).first().status = "inactive"
        db.session.commit()
    assert punch(client, token, "4827").get_json()["error"] == "Invalid PIN."
    # A tablet at another location of the same company doesn't know staff from here.
    with app.app_context():
        Employment.query.filter_by(user_id=world.staff_a).first().status = "active"
        db.session.commit()
    uptown = client.post("/kiosk/devices", headers=world.headers(world.owner_a), json={"location_id": world.loc_a2})
    assert uptown.status_code == 403  # owner isn't employed at Uptown in this world
    b_token = tablet(client, world, who=world.owner_b, loc=world.loc_b)
    assert punch(client, b_token, "5928").get_json()["error"] == "Invalid PIN."


def test_cross_company_pin_does_not_unlock(app, client, world):
    set_pin(client, world, world.owner_b, "4827")  # company B
    shift_now(world, world.owner_b, loc=world.loc_b)
    token_a = tablet(client, world)  # company A tablet
    assert punch(client, token_a, "4827").get_json()["error"] == "Invalid PIN."


def test_outside_clock_in_window(client, world):
    # 45 min ahead: too early, yet still "today" for the tablet even just before midnight.
    shift_now(world, world.staff_a, minutes_from_now=45)
    set_pin(client, world, world.staff_a)
    token = tablet(client, world)
    res = punch(client, token, "4827")
    assert res.status_code == 400 and "Too early" in res.get_json()["error"]


def test_no_shift_today(client, world):
    set_pin(client, world, world.staff_a)
    token = tablet(client, world)
    res = punch(client, token, "4827")
    assert res.status_code == 400 and "not scheduled" in res.get_json()["error"]


def test_manager_only_mode_blocks_tablet(app, client, world):
    with app.app_context():
        Company.query.get(world.comp_a).clock_in_method = "manager_only"
        db.session.commit()
    shift_now(world, world.staff_a)
    set_pin(client, world, world.staff_a)
    token = tablet(client, world)
    assert "managed by your manager" in punch(client, token, "4827").get_json()["error"]


def test_tablet_skips_phone_gps_but_kiosk_mode_blocks_phone(app, client, world):
    # GPS mode with store coordinates: the tablet is the proof of presence.
    with app.app_context():
        from models import Location
        loc = Location.query.get(world.loc_a)
        loc.loc_lat, loc.loc_lng = 43.65, -79.38
        db.session.commit()
    sid = shift_now(world, world.staff_a)
    set_pin(client, world, world.staff_a)
    token = tablet(client, world)
    assert punch(client, token, "4827").get_json()["status"] == "clocked_in"
    # Tablet-only mode: phones can't clock in.
    client.put("/time-entries/settings", headers=world.headers(world.manager_a), json={"clock_in_method": "kiosk_pin"})
    res = client.post("/time-entries/clock-in", headers=world.headers(world.staff_a2), json={"latitude": 43.65, "longitude": -79.38})
    assert res.status_code == 400 and "punch-in tablet" in res.get_json()["error"]
    assert sid


def test_revoked_tablet_stops_working(client, world):
    token = tablet(client, world)
    dev = client.get(f"/kiosk/devices?location_id={world.loc_a}", headers=world.headers(world.manager_a)).get_json()["devices"][0]
    assert client.delete(f"/kiosk/devices/{dev['device_id']}", headers=world.headers(world.manager_a)).status_code == 200
    assert punch(client, token, "4827").status_code == 401


def test_punch_rate_limited(client, world):
    from extensions import limiter
    token = tablet(client, world)
    limiter.enabled = True
    try:
        limiter.reset()
        codes = [punch(client, token, f"{n:04d}").status_code for n in range(14)]
    finally:
        limiter.enabled = False
    assert 429 in codes and codes.count(429) == 2  # 12 per minute per tablet


def test_pin_never_logged(app, client, world, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    shift_now(world, world.staff_a)
    set_pin(client, world, world.staff_a, "4827")
    token = tablet(client, world)
    punch(client, token, "4827")
    punch(client, token, "6153")
    assert "4827" not in caplog.text and "6153" not in caplog.text


def test_missing_or_weak_secret_is_a_clear_config_error(app, client, world, caplog):
    import logging
    caplog.set_level(logging.DEBUG)
    token = tablet(client, world)
    good = app.config["KIOSK_PIN_SECRET"]
    try:
        for bad in (None, "", "replace-with-a-long-random-string", "short", app.config["JWT_SECRET_KEY"]):
            app.config["KIOSK_PIN_SECRET"] = bad
            res = set_pin(client, world, world.staff_a)
            assert res.status_code == 503 and res.get_json()["code"] == "KIOSK_NOT_CONFIGURED", (bad, res.get_json())
            assert "KIOSK_PIN_SECRET" in res.get_json()["error"]
            assert punch(client, token, "4827").status_code == 503
            if bad:
                assert bad not in res.get_data(as_text=True)  # never echoes the value
    finally:
        app.config["KIOSK_PIN_SECRET"] = good
    assert good not in caplog.text
    assert set_pin(client, world, world.staff_a).status_code == 200


def test_pin_hash_does_not_depend_on_jwt_secret(app, client, world):
    set_pin(client, world, world.staff_a)
    with app.app_context():
        before = Employment.query.filter_by(user_id=world.staff_a).first().kiosk_pin_hash
        from services.kiosk_service import pin_hash
        old_jwt = app.config["JWT_SECRET_KEY"]
        app.config["JWT_SECRET_KEY"] = "a-rotated-jwt-secret-that-is-long-enough-0000"
        try:
            assert pin_hash(world.comp_a, "4827") == before  # JWT rotation leaves PINs alone
        finally:
            app.config["JWT_SECRET_KEY"] = old_jwt


def test_zero_pin_is_too_easy(client, world):
    res = set_pin(client, world, world.staff_a, "0000")
    assert res.status_code == 400 and "too easy" in res.get_json()["error"]


# ── Start screen: today's list, then the person's own actions ────────────────
def today(client, token):
    r = client.get("/kiosk/today", headers={"X-Kiosk-Token": token})
    assert r.status_code == 200, r.get_json()
    return r.get_json()["people"]


def pick(client, token, user_id, pin, action):
    return client.post("/kiosk/punch", headers={"X-Kiosk-Token": token},
                       json={"user_id": user_id, "pin": pin, "action": action})


def test_today_lists_who_works_here_nearest_start_first(app, client, world):
    shift_now(world, world.staff_a, minutes_from_now=3)            # about to start
    shift_now(world, world.manager_a, minutes_from_now=-120, hours=8)  # started 2h ago
    token = tablet(client, world)
    people = today(client, token)
    assert [p["user_id"] for p in people] == [world.staff_a, world.manager_a]
    sam = people[0]
    assert sam["name"] == "Sam S." and sam["status"] == "not_started" and sam["options"] == ["clock_in"]
    assert sam["start"] and sam["end"] and sam["role"] is None
    assert set(sam) == {"user_id", "name", "role", "start", "end", "status", "since", "options", "has_pin", "break"}
    assert sam["has_pin"] is False
    assert client.get("/kiosk/today", headers={"X-Kiosk-Token": "nope"}).status_code == 401


def test_each_status_offers_only_its_actions_and_clock_out_leaves_the_list(app, client, world):
    shift_now(world, world.staff_a, minutes_from_now=-5, hours=0.25)
    set_pin(client, world, world.staff_a)
    token = tablet(client, world)
    sam = world.staff_a

    r = pick(client, token, sam, "4827", "clock_out")               # not started: clock in only
    assert r.status_code == 400 and r.get_json()["error"] == "You're not clocked in."
    assert pick(client, token, sam, "4827", "clock_in").get_json()["status"] == "clocked_in"
    p = today(client, token)[0]
    assert p["status"] == "working" and p["options"] == ["break_start", "clock_out"] and p["since"]

    assert pick(client, token, sam, "4827", "clock_in").get_json()["error"] == "You're already clocked in."
    body = pick(client, token, sam, "4827", "break_start").get_json()
    assert body["status"] == "break_started" and body["break_minutes"] == 30 and body["time"]
    assert today(client, token)[0]["options"] == ["break_end"]
    assert pick(client, token, sam, "4827", "clock_out").get_json()["error"] == "End your break first."
    assert pick(client, token, sam, "4827", "break_end").get_json()["status"] == "break_ended"

    body = pick(client, token, sam, "4827", "clock_out").get_json()
    assert body["status"] == "clocked_out" and body["worked_minutes"] is not None
    assert today(client, token) == []                                 # done for the day


def test_someone_elses_pin_on_your_name_is_an_invalid_pin(app, client, world):
    shift_now(world, world.staff_a)
    shift_now(world, world.manager_a)
    set_pin(client, world, world.staff_a, "4827")
    set_pin(client, world, world.manager_a, "5938")
    token = tablet(client, world)
    r = pick(client, token, world.staff_a, "5938", "clock_in")       # the manager's PIN on Sam
    assert r.status_code == 400 and r.get_json() == {"error": "Invalid PIN.", "code": "INVALID_PIN"}
    with app.app_context():
        assert TimeEntry.query.count() == 0
        assert KioskDevice.query.first().failed_attempts == 1       # counts toward the lockout


def test_a_borrowed_person_punches_on_the_other_stores_tablet(app, client, world):
    from services.rbac_service import sync_owner_level_access
    with app.app_context():
        sync_owner_level_access(world.comp_a)                         # owner at Uptown too
    up_token = tablet(client, world, who=world.owner_a, loc=world.loc_a2)
    # Sam works at Downtown; an owner puts him on one Uptown shift.
    start = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=5)
    sid = world.shift(world.loc_a2, start, hours=4, status="published")
    assert client.post(f"/shifts/{sid}/assign", headers=world.headers(world.owner_a),
                       json={"user_id": world.staff_a, "allow_outside_availability": True}).status_code == 200
    set_pin(client, world, world.staff_a)
    assert [p["user_id"] for p in today(client, up_token)] == [world.staff_a]
    r = pick(client, up_token, world.staff_a, "4827", "clock_in")
    assert r.status_code == 200 and r.get_json()["status"] == "clocked_in", r.get_json()


def test_short_names_never_show_a_full_surname_or_email():
    from types import SimpleNamespace as U
    from services.kiosk_service import KioskService
    n = KioskService._short_name
    assert n(U(display_name="Riley Chen", username="x")) == "Riley C."
    assert n(U(display_name="Mary Anne Smith", username="x")) == "Mary S."
    assert n(U(display_name="", username="jordan.lee@example.test")) == "Jordan L."
    assert n(U(display_name="Cher", username="x")) == "Cher"


def test_two_break_taps_at_once_make_one_break(app, client, world):
    """A double-tap sends two requests together; the open time entry is locked while a
    break starts, so the second is refused instead of opening a second break."""
    import threading
    from models import BreakEntry
    shift_now(world, world.staff_a, minutes_from_now=-5, hours=2)
    set_pin(client, world, world.staff_a)
    token = tablet(client, world)
    assert pick(client, token, world.staff_a, "4827", "clock_in").status_code == 200
    results = []

    def tap():
        with app.test_client() as c:
            results.append(pick(c, token, world.staff_a, "4827", "break_start").status_code)

    threads = [threading.Thread(target=tap) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with app.app_context():
        assert BreakEntry.query.filter(BreakEntry.break_end.is_(None)).count() == 1
    assert sorted(results) == [200, 400]


# ── No PIN yet: manager override ─────────────────────────────────────────────
def override(client, token, user_id, manager_pin, action="clock_in"):
    return client.post("/kiosk/punch", headers={"X-Kiosk-Token": token},
                       json={"user_id": user_id, "manager_pin": manager_pin, "action": action})


def test_a_manager_clocks_in_someone_without_a_pin(app, client, world):
    shift_now(world, world.staff_a, minutes_from_now=-5)
    set_pin(client, world, world.manager_a, "5938")
    token = tablet(client, world)
    assert today(client, token)[0]["has_pin"] is False
    r = override(client, token, world.staff_a, "5938")
    assert r.status_code == 200, r.get_json()
    body = r.get_json()
    assert body["status"] == "clocked_in" and body["approved_by"] == "Max M." and body["first_name"] == "Sam"
    with app.app_context():
        e = TimeEntry.query.filter_by(user_id=world.staff_a).one()
        assert "approved by Max M. (no PIN yet)" in e.notes


def test_override_refused_for_staff_pins_own_punches_and_people_with_a_pin(app, client, world):
    shift_now(world, world.staff_a, minutes_from_now=-5)
    shift_now(world, world.manager_a, minutes_from_now=-5)
    token = tablet(client, world)
    set_pin(client, world, world.manager_a, "5938")
    # The manager approving their own punch (they have a PIN, so it's refused anyway).
    assert override(client, token, world.manager_a, "5938").get_json()["code"] == "INVALID_PIN"
    # A team member's PIN can't approve.
    with app.app_context():
        from models import AppUser
        from utils.security import hash_password
        u = AppUser(username="t2@a.test", user_email="t2@a.test", user_password=hash_password("x" * 10), is_verified=True)
        db.session.add(u); db.session.flush()
        staff = Employment.query.filter_by(user_id=world.staff_a).first()
        db.session.add(Employment(user_id=u.user_id, comp_id=world.comp_a, location_id=world.loc_a,
                                  role_id=staff.role_id, status="active"))
        db.session.commit()
        t2 = u.user_id
    set_pin(client, world, t2, "6274")
    assert override(client, token, world.staff_a, "6274").get_json()["code"] == "INVALID_PIN"
    # Once Sam has a PIN, nobody can punch for him with theirs.
    set_pin(client, world, world.staff_a, "4827")
    assert override(client, token, world.staff_a, "5938").get_json()["code"] == "INVALID_PIN"
    with app.app_context():
        assert TimeEntry.query.count() == 0
        assert KioskDevice.query.first().failed_attempts == 3


# ── Seeing your own PIN ──────────────────────────────────────────────────────
def test_you_can_see_your_own_pin_and_nobody_else_can(app, client, world):
    assert client.get("/kiosk/pin", headers=world.headers(world.staff_a)).get_json()["can_show"] is False
    set_pin(client, world, world.staff_a, "4827")
    assert client.get("/kiosk/pin", headers=world.headers(world.staff_a)).get_json()["can_show"] is True
    r = client.get("/kiosk/pin/reveal", headers=world.headers(world.staff_a))
    assert r.status_code == 200 and r.get_json() == {"pin": "4827"} and r.headers["Cache-Control"] == "no-store"
    # A manager calling it gets their own (none), never Sam's.
    r = client.get("/kiosk/pin/reveal", headers=world.headers(world.manager_a))
    assert r.status_code == 404 and r.get_json()["code"] == "NOT_STORED"
    with app.app_context():
        e = Employment.query.filter_by(user_id=world.staff_a).first()
        assert e.kiosk_pin_encrypted and "4827" not in e.kiosk_pin_encrypted


def test_pins_set_before_this_change_ask_to_change_once(app, client, world):
    set_pin(client, world, world.staff_a, "4827")
    with app.app_context():
        for e in Employment.query.filter_by(user_id=world.staff_a).all():
            e.kiosk_pin_encrypted = None
        db.session.commit()
    r = client.get("/kiosk/pin/reveal", headers=world.headers(world.staff_a))
    assert r.status_code == 404 and "Change your PIN once" in r.get_json()["error"]


def test_a_manager_reset_clears_the_readable_copy_too(app, client, world):
    set_pin(client, world, world.staff_a, "4827")
    assert client.delete(f"/kiosk/pin/{world.staff_a}", headers=world.headers(world.manager_a)).status_code == 200
    with app.app_context():
        assert all(e.kiosk_pin_encrypted is None for e in Employment.query.filter_by(user_id=world.staff_a))
    assert client.get("/kiosk/pin/reveal", headers=world.headers(world.staff_a)).status_code == 404


# ── Setup codes: no manager login on the tablet ──────────────────────────────
def test_a_setup_code_turns_a_signed_out_tablet_into_the_punch_screen(app, client, world):
    r = client.post("/kiosk/setup-codes", headers=world.headers(world.manager_a),
                    json={"location_id": world.loc_a, "name": "Front counter"})
    assert r.status_code == 201
    code = r.get_json()["code"]
    assert len(code) == 9 and code[4] == "-" and r.get_json()["expires_in_minutes"] == 10
    # The tablet: no Authorization header at all. Lower case and no dash are fine too.
    r = client.post("/kiosk/redeem", json={"code": code.replace("-", "").lower()})
    assert r.status_code == 201, r.get_json()
    token = r.get_json()["token"]
    assert client.get("/kiosk/session", headers={"X-Kiosk-Token": token}).get_json()["location"] == "Downtown"
    # One use only.
    assert client.post("/kiosk/redeem", json={"code": code}).status_code == 400
    with app.app_context():
        from models import KioskSetupCode
        row = KioskSetupCode.query.one()
        assert row.used_at and code.replace("-", "") not in row.code_hash


def test_setup_codes_expire_and_only_managers_make_them(app, client, world):
    assert client.post("/kiosk/setup-codes", headers=world.headers(world.staff_a),
                       json={"location_id": world.loc_a}).status_code == 403
    assert client.post("/kiosk/setup-codes", headers=world.headers(world.manager_a),
                       json={"location_id": world.loc_b}).status_code == 403
    code = client.post("/kiosk/setup-codes", headers=world.headers(world.manager_a),
                       json={"location_id": world.loc_a}).get_json()["code"]
    with app.app_context():
        from models import KioskSetupCode
        KioskSetupCode.query.one().expires_at = datetime.utcnow() - timedelta(seconds=1)
        db.session.commit()
    r = client.post("/kiosk/redeem", json={"code": code})
    assert r.status_code == 400 and "isn't valid" in r.get_json()["error"]
    assert client.post("/kiosk/redeem", json={"code": "ABCD-EFGH"}).status_code == 400


def test_the_tablet_list_shows_who_is_due_a_break(app, client, world):
    from models import TimeEntry as TE
    start = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=6)
    sid = world.shift(world.loc_a, start, hours=9, assign=[world.staff_a], status="published")
    with app.app_context():
        db.session.add(TE(user_id=world.staff_a, shift_id=sid, clock_in=start))
        db.session.commit()
    token = tablet(client, world)
    sam = today(client, token)[0]
    assert sam["status"] == "working" and sam["break"]["status"] == "overdue"
