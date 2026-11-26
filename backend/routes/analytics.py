# routes/analytics.py
from flask              import Blueprint
from flask_jwt_extended import jwt_required
from controllers.analytics_controller import AnalyticsController

analytics_bp = Blueprint('analytics', __name__, url_prefix='/admin/analytics')
ctrl         = AnalyticsController()


@analytics_bp.get('/')
@jwt_required()
def get_analytics():
    return ctrl.get_analytics()


@analytics_bp.get('/breaks')
@jwt_required()
def break_suggestions():
    return ctrl.break_suggestions()


@analytics_bp.get('/employees')
@jwt_required()
def employee_hours():
    return ctrl.employee_hours()