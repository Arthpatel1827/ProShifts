# routes/kiosk.py
"""Personal clock-in PINs and the punch-in tablet."""
import hashlib

from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required

from extensions import limiter
from services.kiosk_service import INVALID_PIN, KioskLocked, KioskNotConfigured, KioskService

router = Blueprint("kiosk", __name__, url_prefix="/kiosk")
svc = KioskService()


def _device_key():
    """Rate-limit punches per tablet (all tablets reach Flask through the same web server)."""
    token = request.headers.get("X-Kiosk-Token", "")
    return "kiosk:" + hashlib.sha256(token.encode()).hexdigest()[:24] if token else f"kiosk-anon:{request.remote_addr}"


def _err(e, code):
    return jsonify({"error": str(e)}), code


@router.errorhandler(KioskNotConfigured)
def _not_configured(e):
    return jsonify({"error": str(e), "code": e.code}), 503


# ── The employee's own PIN ────────────────────────────────────────────────────
@router.get("/pin")
@jwt_required()
def pin_status():
    return jsonify(svc.pin_status(int(get_jwt_identity()))), 200


@router.get("/pin/reveal")
@jwt_required()
@limiter.limit("20 per hour")
def reveal_pin():
    """The signed-in employee's own PIN (profile → Show). Never anyone else's."""
    try:
        resp = jsonify({"pin": svc.reveal_pin(int(get_jwt_identity()))})
        resp.headers["Cache-Control"] = "no-store"
        return resp, 200
    except LookupError as e:
        return jsonify({"error": str(e), "code": "NOT_STORED"}), 404


@router.put("/pin")
@jwt_required()
@limiter.limit("10 per hour")
def set_pin():
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(svc.set_pin(int(get_jwt_identity()), d.get("pin"), d.get("confirm"))), 200
    except PermissionError as e:
        return _err(e, 403)
    except ValueError as e:
        return _err(e, 400)


@router.delete("/pin/<int:user_id>")
@jwt_required()
def reset_pin(user_id):
    try:
        svc.clear_pin(manager_user_id=int(get_jwt_identity()), target_user_id=user_id)
        return jsonify({"message": "PIN reset. They can set a new one in the app."}), 200
    except PermissionError as e:
        return _err(e, 403)
    except ValueError as e:
        return _err(e, 404)


# ── Tablets (managers) ────────────────────────────────────────────────────────
@router.post("/devices")
@jwt_required()
@limiter.limit("20 per hour")
def create_device():
    d = request.get_json(silent=True) or {}
    try:
        dev, token = svc.create_device(manager_user_id=int(get_jwt_identity()),
                                       location_id=int(d.get("location_id") or 0), name=d.get("name"))
        return jsonify({"device": svc.serialize_device(dev), "token": token}), 201
    except PermissionError as e:
        return _err(e, 403)


@router.post("/setup-codes")
@jwt_required()
@limiter.limit("20 per hour")
def create_setup_code():
    """A manager, on their own phone or computer: a one-time code to type on the tablet."""
    d = request.get_json(silent=True) or {}
    try:
        return jsonify(svc.create_setup_code(manager_user_id=int(get_jwt_identity()),
                                             location_id=int(d.get("location_id") or 0),
                                             name=d.get("name"))), 201
    except PermissionError as e:
        return _err(e, 403)


@router.post("/redeem")
@limiter.limit("10 per minute;30 per hour")
def redeem_setup_code():
    """The tablet, signed in as nobody: trade a setup code for the device token."""
    d = request.get_json(silent=True) or {}
    try:
        dev, token = svc.redeem_setup_code(d.get("code"))
    except ValueError as e:
        return _err(e, 400)
    return jsonify({"device": svc.serialize_device(dev), "token": token}), 201


@router.get("/devices")
@jwt_required()
def list_devices():
    try:
        devs = svc.list_devices(manager_user_id=int(get_jwt_identity()),
                                location_id=request.args.get("location_id", type=int) or 0)
        return jsonify({"devices": [svc.serialize_device(x) for x in devs]}), 200
    except PermissionError as e:
        return _err(e, 403)


@router.delete("/devices/<int:device_id>")
@jwt_required()
def revoke_device(device_id):
    try:
        svc.revoke_device(manager_user_id=int(get_jwt_identity()), device_id=device_id)
        return jsonify({"message": "Tablet removed"}), 200
    except PermissionError as e:
        return _err(e, 403)
    except ValueError as e:
        return _err(e, 404)


# ── The tablet itself (device token, no user login) ───────────────────────────
@router.get("/session")
@limiter.limit("60 per minute", key_func=_device_key)
def session():
    dev = svc.device_for_token(request.headers.get("X-Kiosk-Token", ""))
    if not dev:
        return jsonify({"error": "This tablet isn't set up. Ask a manager."}), 401
    loc = dev.location
    return jsonify({
        "device": dev.name,
        "location": loc.loc_name if loc else None,
        "company": loc.company.comp_name if loc and loc.company else None,
        "timezone": loc.timezone if loc else "UTC",
    }), 200


@router.get("/today")
@limiter.limit("60 per minute", key_func=_device_key)
def today():
    """The start screen: who's working here today and what each of them can do now."""
    dev = svc.device_for_token(request.headers.get("X-Kiosk-Token", ""))
    if not dev:
        return jsonify({"error": "This tablet isn't set up. Ask a manager."}), 401
    return jsonify(svc.today_list(dev)), 200


@router.post("/punch")
@limiter.limit("12 per minute;150 per hour", key_func=_device_key)
def punch():
    dev = svc.device_for_token(request.headers.get("X-Kiosk-Token", ""))
    if not dev:
        return jsonify({"error": "This tablet isn't set up. Ask a manager."}), 401
    d = request.get_json(silent=True) or {}
    try:
        user_id = d.get("user_id")
        if user_id is not None and not str(user_id).isdigit():
            return jsonify({"error": INVALID_PIN, "code": "INVALID_PIN"}), 400
        return jsonify(svc.punch(dev, d.get("pin"), d.get("action") or "auto", user_id,
                                 manager_pin=d.get("manager_pin"))), 200
    except KioskLocked as e:
        return _err(e, 423)
    except ValueError as e:
        # INVALID_PIN for anything about who you are; rule messages (too early…) otherwise.
        return jsonify({"error": str(e), "code": "INVALID_PIN" if str(e) == INVALID_PIN else "NOT_ALLOWED"}), 400
