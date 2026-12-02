"""Moving someone permanently to another store of the same company.

Only an owner or general manager can do it (they manage every store; managers only see their
own). The person keeps the same job record — pay rate, hours limit, availability, clock-in PIN
and history all come along — and gets the same-named role at the new store (created as a custom
role if that store doesn't have one yet). Their upcoming shifts at the old store are released
(left open for someone else); past shifts and worked time are never touched.
"""
from datetime import datetime, timezone

from extensions import db
from models import Channel, ChannelMember, Employment, Location, Role, Shift, ShiftAssignment
from utils.roles import GENERAL_MANAGER, emp_level


class TransferService:
    def _check(self, *, caller_user_id, user_id, from_location_id, to_location_id):
        if from_location_id == to_location_id:
            raise ValueError("Pick a different store to move them to.")
        caller = Employment.query.filter_by(user_id=caller_user_id, location_id=from_location_id,
                                            status="active").first()
        if not caller or emp_level(caller) < GENERAL_MANAGER:
            raise PermissionError("Only an owner or general manager can move someone to another store.")
        target = Location.query.filter_by(loc_id=to_location_id, comp_id=caller.comp_id).first()
        if not target:
            raise ValueError("That store isn't part of your company.")
        emp = Employment.query.filter_by(user_id=user_id, location_id=from_location_id,
                                         comp_id=caller.comp_id, status="active").first()
        if not emp:
            raise ValueError("This person doesn't work at that store.")
        if emp_level(emp) >= GENERAL_MANAGER:
            raise ValueError("Owners and general managers already work at every store.")
        if user_id == caller_user_id:
            raise ValueError("You can't move yourself.")
        if Employment.query.filter_by(user_id=user_id, location_id=to_location_id, status="active").first():
            raise ValueError(f"They already work at {target.loc_name}.")
        upcoming = (ShiftAssignment.query.join(Shift, Shift.shift_id == ShiftAssignment.shift_id)
                    .filter(ShiftAssignment.user_id == user_id,
                            Shift.location_id == from_location_id,
                            Shift.status != "cancelled",
                            Shift.start_time > datetime.now(timezone.utc)).all())
        return emp, target, upcoming

    def preview(self, **kw):
        """What a move would do, without doing it (for the confirmation dialog)."""
        emp, target, upcoming = self._check(**kw)
        return {"to_location": target.loc_name, "role": emp.role.name if emp.role else None,
                "upcoming_shifts_released": len(upcoming)}

    def transfer(self, **kw):
        emp, target, upcoming = self._check(**kw)
        from_location_id, user_id = kw["from_location_id"], kw["user_id"]
        role_name = emp.role.name if emp.role else "Staff"
        role = Role.query.filter(Role.location_id == target.loc_id,
                                 db.func.lower(Role.name) == role_name.lower()).first()
        if not role:
            role = Role(name=role_name, location_id=target.loc_id, is_system=False,
                        created_by=kw["caller_user_id"])
            db.session.add(role)
            db.session.flush()

        released = [a.shift_id for a in upcoming]
        for a in upcoming:
            db.session.delete(a)
        # Out of the old store's channels (direct messages stay), like any employee who leaves.
        for m in (db.session.query(ChannelMember)
                  .join(Channel, Channel.channel_id == ChannelMember.channel_id)
                  .filter(ChannelMember.user_id == user_id, Channel.location_id == from_location_id,
                          Channel.channel_type != "direct").all()):
            db.session.delete(m)
        emp.location_id, emp.role_id = target.loc_id, role.role_id
        db.session.commit()

        from services.messaging_service import MessagingService
        from services.notification_service import NotificationService
        try:
            MessagingService().on_employment_changed(user_id, target.loc_id)
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Couldn't add the moved employee to #general")
        NotificationService().create(
            user_id=user_id, notif_type="general", title="You've moved stores",
            body=f"You now work at {target.loc_name} as {role.name}."
                 + (f" {len(released)} upcoming shift(s) at your old store were released." if released else ""),
            data={"location_id": target.loc_id},
        )
        return {"to_location": target.loc_name, "role": role.name,
                "upcoming_shifts_released": len(released), "released_shift_ids": released}
