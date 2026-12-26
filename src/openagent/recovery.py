"""Offline reconciliation before starting any application process on a restore."""

from .tower import Refusal


def reconcile(db, still_admitted, safe_to_resume):
    """Operator-supplied checks must use current authoritative external decisions.

    Call with an offline migration transaction. Refuse unresolved outbound events.
    No caller-provided SQL or messaging operation can invoke this function.
    """
    if db.autocommit:
        raise ValueError("reconciliation needs a transaction")
    db.execute(
        "LOCK TABLE tower.presence,rooms.member,rooms.outbox IN ACCESS EXCLUSIVE MODE"
    )
    db.execute("UPDATE tower.presence SET withdrawn=true")
    db.execute("UPDATE rooms.member SET state='revoked' WHERE state='invited'")
    for (
        scope,
        room,
        principal,
    ) in db.execute("""SELECT r.scope,r.id,m.principal FROM rooms.room r
        JOIN rooms.member m ON m.room_id=r.id WHERE m.state='joined'""").fetchall():
        if still_admitted(scope, room, principal) is not True:
            db.execute(
                "UPDATE rooms.member SET state='revoked' WHERE room_id=%s AND principal=%s",
                (room, principal),
            )
    for event, mid in db.execute(
        "SELECT event,message_id FROM rooms.outbox WHERE NOT completed"
    ).fetchall():
        if safe_to_resume(event, mid) is not True:
            raise Refusal("reconcile", 409)
