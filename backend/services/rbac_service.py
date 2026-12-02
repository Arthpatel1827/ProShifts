from utils.roles import (APPROVER_ROLES, MANAGER_ROLES, OWNER_ROLES,  # noqa: F401  (re-exported)
                         GENERAL_MANAGER, MANAGER, OWNER, TEAM, level)


def can_modify_role(current_emp, target_emp):
    """Owners change anyone but another owner; a General Manager changes anyone below GM;
    a Manager changes team members only."""
    current, target = level(current_emp.role), level(target_emp.role)
    if current == OWNER:
        return target < OWNER
    if current == GENERAL_MANAGER:
        return target < GENERAL_MANAGER
    if current == MANAGER:
        return target == TEAM
    return False

# ── Location-scoped guards ────────────────────────────────────────────────────
# Every location-scoped endpoint must check the caller's employment *at that
# location*. Checking "is a manager somewhere" lets a manager at company A read
# company B's data by changing location_id in the request.



def location_employment(user_id: int, location_id: int):
    from models import Employment
    if not location_id:
        return None
    return Employment.query.filter_by(
        user_id=user_id, location_id=location_id, status="active"
    ).first()


def require_location_member(user_id: int, location_id: int):
    emp = location_employment(user_id, location_id)
    if not emp:
        raise PermissionError("Not an employee at this location")
    return emp


def require_location_role(user_id: int, location_id: int, roles=MANAGER_ROLES):
    emp = require_location_member(user_id, location_id)
    if (emp.role.name if emp.role else "").lower() not in roles:
        raise PermissionError("Manager access required")
    return emp


def company_role_employment(user_id: int, roles=APPROVER_ROLES):
    """The caller's first active employment holding one of `roles`, or None."""
    from models import Employment
    for emp in Employment.query.filter_by(user_id=user_id, status="active").all():
        if emp.role and emp.role.name.lower() in roles:
            return emp
    return None


# ── Owner-level access at every store ─────────────────────────────────────────
def sync_owner_level_access(comp_id: int) -> int:
    """Owners and General Managers manage every store of their company.

    Every permission check in ProShifts is per store (an employment at that location), so an
    owner-level person gets an employment at each store with their owner-level role. Run after
    someone becomes Owner/GM and after a store is added. Only ever adds or raises access; never
    lowers anyone. Returns how many employments were added or raised.
    """
    from extensions import db
    from models import Employment, Location, Role

    holders = {}   # user_id -> highest owner-level role name
    for e in Employment.query.filter_by(comp_id=comp_id, status="active").all():
        if e.role and level(e.role) >= GENERAL_MANAGER:
            best = holders.get(e.user_id)
            if best is None or level(e.role) > level(best):
                holders[e.user_id] = e.role.name
    if not holders:
        return 0

    changed, joined = 0, []
    for loc in Location.query.filter_by(comp_id=comp_id).all():
        for user_id, role_name in holders.items():
            role = Role.query.filter(Role.location_id == loc.loc_id,
                                     db.func.lower(Role.name) == role_name.lower()).first()
            if not role:
                role = Role(name=role_name, location_id=loc.loc_id, is_system=True)
                db.session.add(role)
                db.session.flush()
            emp = Employment.query.filter_by(user_id=user_id, location_id=loc.loc_id).first()
            if emp is None:
                db.session.add(Employment(user_id=user_id, comp_id=comp_id, location_id=loc.loc_id,
                                          role_id=role.role_id, status="active"))
            elif emp.status != "active" or level(emp.role) < level(role):
                emp.status, emp.role_id = "active", role.role_id
            else:
                continue
            changed += 1
            joined.append((user_id, loc.loc_id))
    db.session.commit()
    if joined:
        from services.messaging_service import MessagingService
        for user_id, loc_id in joined:
            try:
                MessagingService().on_employment_changed(user_id, loc_id)
            except Exception:
                import logging
                logging.getLogger(__name__).exception("Couldn't add owner-level user to #general")
    return changed


def drop_owner_level_access(user_id: int, comp_id: int, keep_emp_id: int) -> int:
    """Someone stopped being Owner/GM at their own store: end the owner-level access the sync
    gave them at the company's other stores. Their other, ordinary jobs are left alone."""
    from extensions import db
    from models import Employment
    n = 0
    for e in Employment.query.filter_by(user_id=user_id, comp_id=comp_id, status="active").all():
        if e.emp_id != keep_emp_id and e.role and level(e.role) >= GENERAL_MANAGER:
            e.status = "inactive"
            n += 1
    db.session.commit()
    return n
