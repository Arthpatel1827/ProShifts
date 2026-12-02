"""Role levels, in one place.

    Owner (5) > General Manager (4) > Manager (3) > Supervisor (2) > team member (1)

Team members are Staff and every custom role (Barista, Cashier, Cook, ...). Roles are per store,
so these are matched by name, case-insensitively.

* A General Manager has the same powers as an Owner (billing, pay, every store), with one
  exception: only an Owner can make someone a General Manager or change an Owner/GM.
* On the schedule, anyone can work a shift for their own level or below, never above.
  Team members may cover each other's roles (the schedule warns that it's a different role).
"""
OWNER, GENERAL_MANAGER, MANAGER, SUPERVISOR, TEAM = 5, 4, 3, 2, 1

GENERAL_MANAGER_NAME = "General Manager"
_LEVELS = {"owner": OWNER, "general manager": GENERAL_MANAGER, "manager": MANAGER,
           "supervisor": SUPERVISOR}

# Name tuples for the existing `role.name.lower() in (...)` checks.
OWNER_ROLES    = ("owner", "general manager")                 # owner powers
APPROVER_ROLES = OWNER_ROLES + ("manager",)                   # approve requests, invite, pay
MANAGER_ROLES  = APPROVER_ROLES + ("supervisor",)             # run the schedule


def _name(role_or_name):
    if role_or_name is None:
        return ""
    name = role_or_name if isinstance(role_or_name, str) else getattr(role_or_name, "name", "")
    return (name or "").strip().lower()


def level(role_or_name) -> int:
    """Level of a Role (or role name); unknown and custom roles are team members."""
    return _LEVELS.get(_name(role_or_name), TEAM)


def is_owner_level(role_or_name) -> bool:
    return level(role_or_name) >= GENERAL_MANAGER


def emp_level(emp) -> int:
    return level(emp.role) if emp is not None and emp.role is not None else TEAM
