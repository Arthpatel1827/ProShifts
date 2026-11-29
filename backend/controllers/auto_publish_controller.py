# controllers/auto_publish_controller.py
from flask import jsonify, request
from flask_jwt_extended import get_jwt_identity

from services.auto_publish_service import AutoPublishService

svc = AutoPublishService()


def _run(fn, ok=200):
    try:
        return jsonify(fn()), ok
    except PermissionError as e:
        return jsonify({"error": str(e)}), 403
    except LookupError as e:
        return jsonify({"error": str(e)}), 404
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


class AutoPublishController:

    def get_settings(self):
        location_id = request.args.get("location_id", type=int)
        if not location_id:
            return jsonify({"error": "location_id is required"}), 400
        return _run(lambda: svc.get_settings(caller_user_id=int(get_jwt_identity()), location_id=location_id))

    def update_settings(self):
        data = request.get_json(silent=True) or {}
        if not data.get("location_id") or "enabled" not in data:
            return jsonify({"error": "location_id and enabled are required"}), 400
        return _run(lambda: svc.update_settings(
            caller_user_id=int(get_jwt_identity()), location_id=int(data["location_id"]),
            enabled=bool(data["enabled"]), weekday=data.get("weekday"), publish_time=data.get("time")))

    def list_scheduled(self):
        location_id = request.args.get("location_id", type=int)
        if not location_id:
            return jsonify({"error": "location_id is required"}), 400
        return _run(lambda: {"scheduled": svc.list_scheduled(caller_user_id=int(get_jwt_identity()),
                                                             location_id=location_id)})

    def schedule(self):
        data = request.get_json(silent=True) or {}
        if not data.get("location_id") or not data.get("week_start") or not data.get("publish_at"):
            return jsonify({"error": "location_id, week_start and publish_at are required"}), 400
        return _run(lambda: svc.schedule(caller_user_id=int(get_jwt_identity()), location_id=int(data["location_id"]),
                                         week_start=data["week_start"], publish_at=data["publish_at"]), 201)

    def cancel(self, publish_id):
        return _run(lambda: svc.cancel(caller_user_id=int(get_jwt_identity()), publish_id=publish_id))
