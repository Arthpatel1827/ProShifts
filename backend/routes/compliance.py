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


# ── Attendance exceptions (milestone 3) ─────────────────────────────────────────
from services.attendance_service import AttendanceService  # noqa: E402

attendance = AttendanceService()


@router.get("/exceptions")
@jwt_required()
def list_exceptions():
    a = request.args
    return _run(lambda: {"exceptions": attendance.list(
        caller_user_id=_me(), location_id=_location(), status=a.get("status"), kind=a.get("kind"),
        user_id=a.get("user_id", type=int), date_from=a.get("from"), date_to=a.get("to"))})


@router.get("/exceptions/mine")
@jwt_required()
def my_exceptions():
    return _run(lambda: {"exceptions": attendance.mine(user_id=_me())})


@router.post("/exceptions/<int:exception_id>/status")
@jwt_required()
def set_exception_status(exception_id):
    data = request.get_json(silent=True) or {}
    return _run(lambda: attendance.resolve(caller_user_id=_me(), exception_id=exception_id,
                                           status=data.get("status"), note=data.get("note")))


# ── Pay periods and timesheets (milestone 4) ────────────────────────────────────
from flask import Response  # noqa: E402

from services.pay_period_service import PayPeriodService  # noqa: E402

periods = PayPeriodService()


@router.get("/pay-periods")
@jwt_required()
def list_pay_periods():
    return _run(lambda: periods.list(caller_user_id=_me(), location_id=_location()))


@router.get("/pay-periods/<int:period_id>")
@jwt_required()
def get_pay_period(period_id):
    return _run(lambda: periods.get(caller_user_id=_me(), period_id=period_id))


@router.get("/pay-periods/<int:period_id>/timesheets/<int:user_id>")
@jwt_required()
def get_timesheet(period_id, user_id):
    return _run(lambda: periods.timesheet(caller_user_id=_me(), period_id=period_id, user_id=user_id))


@router.get("/my-timesheet")
@jwt_required()
def my_timesheet():
    return _run(lambda: periods.my_timesheet(user_id=_me(), day=request.args.get("date")))


def _user_arg():
    uid = (request.get_json(silent=True) or {}).get("user_id")
    if not uid:
        raise ValueError("user_id is required")
    return int(uid)


@router.post("/pay-periods/<int:period_id>/approve")
@jwt_required()
def approve_timesheet(period_id):
    return _run(lambda: periods.approve(caller_user_id=_me(), period_id=period_id, user_id=_user_arg()))


@router.post("/pay-periods/<int:period_id>/unapprove")
@jwt_required()
def unapprove_timesheet(period_id):
    return _run(lambda: periods.unapprove(caller_user_id=_me(), period_id=period_id, user_id=_user_arg()))


@router.post("/pay-periods/<int:period_id>/close")
@jwt_required()
def close_pay_period(period_id):
    return _run(lambda: periods.close(caller_user_id=_me(), period_id=period_id))


@router.post("/pay-periods/<int:period_id>/reopen")
@jwt_required()
def reopen_pay_period(period_id):
    reason = (request.get_json(silent=True) or {}).get("reason")
    return _run(lambda: periods.reopen(caller_user_id=_me(), period_id=period_id, reason=reason))


@router.get("/pay-periods/<int:period_id>/export.csv")
@jwt_required()
def export_pay_period(period_id):
    try:
        text, filename = periods.export_csv(caller_user_id=_me(), period_id=period_id)
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except LookupError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return Response(text, mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ── Manager dashboard (milestone 5) ─────────────────────────────────────────────
from services.compliance_dashboard_service import ComplianceDashboardService  # noqa: E402

dashboard = ComplianceDashboardService()


@router.get("/dashboard")
@jwt_required()
def compliance_dashboard():
    return _run(lambda: dashboard.get(caller_user_id=_me(), location_id=_location()))
