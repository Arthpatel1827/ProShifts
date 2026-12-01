# routes/compliance.py
"""Workforce Rules Engine API (docs/rules-engine/)."""
from flask import Blueprint, jsonify, request
from flask_jwt_extended import get_jwt_identity, jwt_required

from services.compliance_service import ComplianceService

router = Blueprint("compliance", __name__, url_prefix="/compliance")
svc = ComplianceService()


def _run(fn, ok=200):
    try:
        return jsonify(fn()), ok
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except LookupError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


def _me():
    return int(get_jwt_identity())


def _location():
    loc = request.args.get("location_id", type=int) or (request.get_json(silent=True) or {}).get("location_id")
    if not loc:
        raise ValueError("location_id is required")
    return int(loc)


@router.get("/rules")
@jwt_required()
def rules():
    return _run(lambda: svc.rules(request.args.get("jurisdiction", "CA-ON")))


@router.get("/policy")
@jwt_required()
def get_policy():
    return _run(lambda: svc.get_policy(caller_user_id=_me(), location_id=_location()))


@router.put("/policy")
@jwt_required()
def update_policy():
    return _run(lambda: svc.update_policy(caller_user_id=_me(), location_id=_location(),
                                          data=request.get_json(silent=True) or {}))


@router.get("/classification/<int:emp_id>")
@jwt_required()
def get_classification(emp_id):
    return _run(lambda: svc.get_classification(caller_user_id=_me(), emp_id=emp_id))


@router.put("/classification/<int:emp_id>")
@jwt_required()
def update_classification(emp_id):
    return _run(lambda: svc.update_classification(caller_user_id=_me(), emp_id=emp_id,
                                                  data=request.get_json(silent=True) or {}))


@router.get("/evaluate")
@jwt_required()
def evaluate():
    return _run(lambda: svc.evaluate(caller_user_id=_me(), location_id=_location(),
                                     week_start=request.args.get("week_start"),
                                     user_id=request.args.get("user_id", type=int)))


@router.get("/me")
@jwt_required()
def my_week():
    return _run(lambda: svc.my_week(user_id=_me(), week_start=request.args.get("week_start")))
