"""Query-building ug mutation logic para sa routes/reservations.py -
one advisory booking per serialized tool, optionally linked by group_id.

Same convention sa ubang *_service modules: matag function mo-dawat ug
bukas nga `conn`, mobalik ug `(data, error)` - `error` None kung
malampuson, o ready `(jsonify(...), status)` tuple kung napakyas.
Structurally mirrors services/unrestriction_service.py (status-flow entity
nga naka-tie sa asset/member/staff), pero lahi sa usa ka butang: ang
creation dili na kinahanglan admin/in_charge review - kung mag-book ug
tool ang staff para sa member, self-approving na dayon, dili parehas sa
unrestriction request nga kinahanglan pa i-review.

IMPORTANTE KAAYO: ang assets.status='reserved' EXCLUSIVE ra sa "naa sa
open checkout-session cart karon dayon" - gina-claim via atomic CAS sa
services/transaction_service.py's add_item_to_checkout_session. Ang
reservation row dinhi DILI GYUD mosuwat sa assets.status. Availability
para sa booking gina-check base sa overlapping 'scheduled' rows sa KINING
table ra, dili base sa asset's own status.

V1 SCOPE: advisory ra ang reservations, dili enforced. Ang asset nga naay
umaabot nga reservation pwede gihapon ma-checkout karong adlawa sa bisan
kinsa - ang staff makakita ra sa "reserved for" banner
(templates/assets/_details_modal.html) ug gamiton ang judgment. Mao ni
ang pinakadako nga risk-reduction decision ani nga feature (wala gi-touch
ang existing checkout CAS).

Ang pag-link sa fulfilled reservation ngadto sa iyang actual checkout
transaction gina-himo sa fulfill_matching_reservation() below - gitawag
sa transaction_service.finish_checkout_session human ma-borrow ang asset
(dili consumable). Best-effort/advisory ra gihapon ni - kung asset+member
match ra ang gina-check, dili strict nga kinahanglan mag-sakto ang
checkout time sa booked window, kay ang staff man gihapon ang mo-decide
kung unsa nga checkout ang "para" sa unsa nga booking.
"""

import logging
from datetime import datetime

from flask import jsonify

from database import sqlite3
from services.notification_service import create_reservation_cancelled_notification
from utils.formatters import full_name
from utils.logger import log_action
from utils.validators import decimal_scan_hex_suffix, escape_like_wildcards

logger = logging.getLogger(__name__)

VALID_STATUSES = ("scheduled", "fulfilled", "cancelled", "expired")


def reservation_conflicts(conn, asset_ids, start_at, end_at):
    """Check the whole selection in one read, using half-open windows."""
    slots = ",".join("?" for _ in asset_ids)
    return conn.execute(
        f"""SELECT asset_id, MIN(id) AS id FROM reservations
            WHERE asset_id IN ({slots}) AND status = 'scheduled'
              AND end_at > ? AND start_at < ?
            GROUP BY asset_id""",
        [*asset_ids, start_at, end_at],
    ).fetchall()


def create_reservation(conn, asset_id, member_id, start_at, end_at, staff, notes=None):
    """Keep the single-asset service entry point for existing callers."""
    return create_reservations(conn, [asset_id], member_id, start_at, end_at, staff, notes)


def create_reservations(conn, asset_ids, member_id, start_at, end_at, staff, notes=None):
    """Serialize the final overlap check and all inserts in one short write transaction."""
    if end_at <= start_at:
        return None, (jsonify(error="end_at must be after start_at"), 400)

    slots = ",".join("?" for _ in asset_ids)
    conn.execute("BEGIN IMMEDIATE")
    try:
        member = conn.execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
        if member is None:
            return None, (jsonify(error="Member not found"), 404)
        rows = conn.execute(
            f"SELECT id, asset_id, name, asset_type, status, deleted_at FROM assets WHERE id IN ({slots})",
            asset_ids,
        )
        assets = {row["id"]: row for row in rows}
        for key in asset_ids:
            asset = assets.get(key)
            if asset is None:
                return None, (jsonify(error="Asset not found"), 404)
            if asset["deleted_at"] is not None:
                return None, (jsonify(error="Cannot reserve a deleted asset"), 400)
            if asset["asset_type"] == "consumable":
                return None, (jsonify(error="Consumables can't be reserved - only serialized assets can"), 400)
            if asset["status"] == "maintenance":
                return None, (jsonify(error=f"{asset['name']} is in maintenance and can't be reserved right now"), 400)

        conflicts = reservation_conflicts(conn, asset_ids, start_at, end_at)
        if conflicts:
            first = conflicts[0]
            name = assets[first["asset_id"]]["name"]
            return None, (jsonify(
                error=f"{name} already has an overlapping reservation",
                reservation_id=first["id"], conflicts=[row["asset_id"] for row in conflicts],
            ), 409)

        member_name = full_name(member["first_name"], member["last_name"], member["middle_name"], member["suffix"])
        ids = []
        audit = []
        for key in asset_ids:
            asset = assets[key]
            cursor = conn.execute(
                """INSERT INTO reservations (asset_id, member_id, staff_id, start_at, end_at, notes)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (key, member_id, staff["id"], start_at, end_at, notes),
            )
            ids.append(cursor.lastrowid)
            audit.append((
                staff["id"], cursor.lastrowid, f"{asset['asset_id']} - {asset['name']} for {member_name}",
                f"Reserved {asset['asset_id']} for {member_name}, {start_at} to {end_at}",
            ))
        result = {"message": "Reservation created", "id": ids[0]}
        if len(ids) > 1:
            # The first row's immutable ID is the shared booking reference.
            conn.execute(f"UPDATE reservations SET group_id = ? WHERE id IN ({slots})", [ids[0], *ids])
            result.update(group_id=ids[0], reservation_ids=ids)
        # log_action commits on each call. Keep all per-tool audit rows atomic here.
        conn.executemany(
            """INSERT INTO audit_log (staff_id, action, target_table, target_id, target_name, details)
               VALUES (?, 'created_reservation', 'reservations', ?, ?, ?)""",
            audit,
        )
        conn.commit()
        return result, None
    except sqlite3.IntegrityError as exc:
        logger.error("Reservation constraint failed: %s", exc)
        return None, (jsonify(error="A database constraint was violated."), 400)
    finally:
        if conn.in_transaction:
            conn.rollback()


def fulfill_matching_reservation(conn, asset_id, member_id, transaction_id):
    """Gitawag sa transaction_service.finish_checkout_session human ma-
    borrow (dili consumable) - kung naay 'scheduled' reservation para ani
    nga asset+member combo nga wala pa mag-expire, i-mark ni siya
    'fulfilled' ug i-link ngadto sa bag-ong transaction
    (fulfilled_transaction_id). Naa nay daghan pero usa ra ang pinakasayo
    (ORDER BY start_at) ang ma-match. Silent no-op kung wala'y match -
    dili ni error, kay dili tanang checkout naay preceding reservation.

    Kani na ang gi-implement nga "later pass" nga gi-mention sa module
    docstring - ang column naa na sukad pa (migration 0057), pero wala
    pay nagsuwat niini hangtod karon."""
    row = conn.execute(
        """
        SELECT id FROM reservations
        WHERE asset_id = ? AND member_id = ? AND status = 'scheduled'
          AND end_at >= datetime('now', 'localtime')
        ORDER BY start_at
        LIMIT 1
        """,
        (asset_id, member_id),
    ).fetchone()
    if row is None:
        return
    conn.execute(
        "UPDATE reservations SET status = 'fulfilled', fulfilled_transaction_id = ? WHERE id = ?",
        (transaction_id, row["id"]),
    )


def _load_scheduled_reservation(conn, reservation_id):
    """Mobalik ug (reservation_row, error_response) - None ang error kung
    naa gyud ang reservation ug 'scheduled' pa gihapon. 404 kung wala
    makit-i, 409 kung dili na 'scheduled'."""
    res = conn.execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()
    if res is None:
        return None, (jsonify({"error": "Reservation not found"}), 404)
    if res["status"] != "scheduled":
        return None, (jsonify({"error": f"This reservation is already {res['status']}"}), 409)
    return res, None


def cancel_reservation(conn, reservation_id, staff):
    """Bisan kinsa pwede mo-cancel sa iyang kaugalingong booking; ang
    admin/in_charge pwede pod mo-cancel sa booking sa lain - apan ang
    tool_keeper DILI pwede mo-cancel sa booking sa laing staff.

    Returns: tuple (result, error) - 404/409/403 kung napakyas."""
    res, error = _load_scheduled_reservation(conn, reservation_id)
    if error:
        return None, error

    if staff["id"] != res["staff_id"] and staff["role"] not in ("admin", "in_charge"):
        return None, (jsonify({"error": "You can only cancel your own reservations"}), 403)

    asset = conn.execute("SELECT asset_id, name FROM assets WHERE id = ?", (res["asset_id"],)).fetchone()
    member = conn.execute(
        "SELECT first_name, last_name, middle_name, suffix FROM members WHERE id = ?", (res["member_id"],)
    ).fetchone()
    member_name = full_name(member["first_name"], member["last_name"], member["middle_name"], member["suffix"]) if member else "the member"

    try:
        conn.execute(
            """
            UPDATE reservations
            SET status = 'cancelled', cancelled_at = datetime('now', 'localtime'), cancelled_by_staff_id = ?
            WHERE id = ?
            """,
            (staff["id"], reservation_id),
        )
        # Only notify the original booking staff member if someone else cancelled it -
        # cancelling your own booking needs no notice.
        if res["staff_id"] != staff["id"] and asset is not None:
            create_reservation_cancelled_notification(conn, reservation_id, res["staff_id"], asset["name"], member_name)
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    log_action(
        conn=conn,
        staff_id=staff["id"],
        action="cancelled_reservation",
        target_table="reservations",
        target_id=reservation_id,
        target_name=f"{asset['asset_id']} - {asset['name']}" if asset else None,
        details=f"Cancelled reservation #{reservation_id}",
    )

    return {"message": "Reservation cancelled"}, None


def get_reservations_context(conn, args, limit, offset, staff):
    """Ang admin/in_charge makakita sa TANANG reservation; ang tool_keeper
    makakita ra sa iyang kaugalingong gi-book.

    Returns: tuple (context, error)."""
    status_filter = args.get("status")
    if status_filter and status_filter not in VALID_STATUSES:
        return None, (jsonify({"error": f"status must be one of: {', '.join(VALID_STATUSES)}"}), 400)

    where_clauses = []
    params = []

    if staff["role"] not in ("admin", "in_charge"):
        where_clauses.append("reservations.staff_id = ?")
        params.append(staff["id"])
    elif args.get("mine") == "1":
        where_clauses.append("reservations.staff_id = ?")
        params.append(staff["id"])

    if status_filter:
        where_clauses.append("reservations.status = ?")
        params.append(status_filter)

    where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""

    total_count = conn.execute(
        f"SELECT COUNT(*) AS cnt FROM reservations {where_sql}", params
    ).fetchone()["cnt"]

    rows = conn.execute(
        f"""
        SELECT reservations.*,
               CASE WHEN reservations.end_at < datetime('now', 'localtime') THEN 'Expired'
                    WHEN reservations.start_at > datetime('now', 'localtime') THEN 'Upcoming'
                    ELSE 'Active' END AS window_label,
               assets.asset_id AS asset_code, assets.name AS asset_name,
               members.first_name, members.last_name, members.middle_name, members.suffix,
               booked_by.username AS staff_username,
               cancelled_by.username AS cancelled_by_username
        FROM reservations
        JOIN assets ON reservations.asset_id = assets.id
        JOIN members ON reservations.member_id = members.id
        JOIN staff AS booked_by ON reservations.staff_id = booked_by.id
        LEFT JOIN staff AS cancelled_by ON reservations.cancelled_by_staff_id = cancelled_by.id
        {where_sql}
        ORDER BY reservations.start_at DESC, reservations.id DESC
        LIMIT ? OFFSET ?
        """,
        params + [limit, offset],
    ).fetchall()

    return {
        "total_count": total_count,
        "limit": limit,
        "offset": offset,
        "status_filter": status_filter or "",
        "reservations_list": rows,
    }, None


def get_reservation_details(conn, reservation_id, staff):
    """Full detail sa usa ka reservation - para sa row-click modal sa
    Reservations table. Parehas role scoping sa get_reservations_context:
    tool_keeper makakita ra sa iyang kaugalingong gi-book, admin/in_charge
    makakita sa tanan. Naa nay linked transaction info kung 'fulfilled' na
    (fulfilled_transaction_id).

    Returns: tuple (reservation_dict, error)."""
    row = conn.execute(
        """
        SELECT reservations.*,
               CASE WHEN reservations.end_at < datetime('now', 'localtime') THEN 'Expired'
                    WHEN reservations.start_at > datetime('now', 'localtime') THEN 'Upcoming'
                    ELSE 'Active' END AS window_label,
               assets.asset_id AS asset_code, assets.name AS asset_name,
               members.first_name, members.last_name, members.middle_name, members.suffix,
               members.barcode_id AS member_barcode,
               booked_by.username AS staff_username,
               cancelled_by.username AS cancelled_by_username
        FROM reservations
        JOIN assets ON reservations.asset_id = assets.id
        JOIN members ON reservations.member_id = members.id
        JOIN staff AS booked_by ON reservations.staff_id = booked_by.id
        LEFT JOIN staff AS cancelled_by ON reservations.cancelled_by_staff_id = cancelled_by.id
        WHERE reservations.id = ?
        """,
        (reservation_id,),
    ).fetchone()
    if row is None:
        return None, (jsonify({"error": "Reservation not found"}), 404)
    if staff["role"] not in ("admin", "in_charge") and row["staff_id"] != staff["id"]:
        return None, (jsonify({"error": "You can only view your own reservations"}), 403)

    result = dict(row)
    if row["group_id"] is not None:
        result["group_items"] = [dict(item) for item in conn.execute(
            """SELECT a.name, a.asset_id, r.status FROM reservations r JOIN assets a ON a.id = r.asset_id
               WHERE r.group_id = ? AND r.staff_id = ? AND r.member_id = ? ORDER BY r.id""",
            (row["group_id"], row["staff_id"], row["member_id"]),
        )]
    result["fulfilled_transaction"] = None
    if row["fulfilled_transaction_id"] is not None:
        txn = conn.execute(
            "SELECT id, status, time_out, time_in, due_date FROM transactions WHERE id = ?",
            (row["fulfilled_transaction_id"],),
        ).fetchone()
        if txn is not None:
            result["fulfilled_transaction"] = dict(txn)

    return result, None


def get_upcoming_reservations_for_asset(conn, asset_id, limit=5):
    """Gigamit sa "RESERVED FOR" banner sa details modal - ang mga
    reservation ra nga importante gihapon ('scheduled', wala pa
    ma-tapos), sunod sa han-ay gikan sa pinakasunod.

    Returns: list[dict]."""
    rows = conn.execute(
        """
        SELECT reservations.*,
               members.first_name, members.last_name, members.middle_name, members.suffix
        FROM reservations
        JOIN members ON reservations.member_id = members.id
        WHERE reservations.asset_id = ? AND reservations.status = 'scheduled'
          AND reservations.end_at >= datetime('now', 'localtime')
        ORDER BY reservations.start_at
        LIMIT ?
        """,
        (asset_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def scan_reservable_asset(conn, code):
    """Return at most two matches so ambiguous scans never silently select a tool."""
    suffix = decimal_scan_hex_suffix(code) if code.isascii() else None
    rows = conn.execute(
        """SELECT id, asset_id, name, status FROM assets
           WHERE deleted_at IS NULL AND asset_type != 'consumable' AND status != 'maintenance'
             AND (UPPER(asset_id) = ? OR UPPER(barcode_id) = ? OR UPPER(rfid_id) = ?
                  OR UPPER(rfid_id) LIKE '%' || ?) LIMIT 2""",
        (code.upper(), code.upper(), code.upper(), suffix),
    )
    return [dict(row) for row in rows]


def search_reservable_assets(conn, q, limit=30):
    """Asset picker para sa Reservations page's "New Reservation" button
    (dili pareha sa Details modal's "Reserve", nga naa nay pre-selected
    asset na - kani nagsugod nga walay asset pa, so kinahanglan naay
    picker una). Nagtugot ra og non-consumable, dili pa deleted nga
    assets, mo-match sa name/asset_id/barcode_id. Blangko nga `q` mobalik
    og pinakabag-o nga assets (browse-all case, parehas sa checkout's
    "Show available members").

    Naa nay filter pud sa status != 'maintenance' - dili logic nga i-offer
    ang asset sa picker kung dili man gyud siya ma-reserve (see
    create_reservation's own guard, kani ra ang UI-side nga counterpart).

    Returns: list[dict] {id, asset_id, name, category, status}."""
    q = (q or "").strip()
    if q:
        like = f"%{escape_like_wildcards(q.upper())}%"
        rows = conn.execute(
            """
            SELECT assets.id, assets.asset_id, assets.name, assets.status,
                   categories.name AS category
            FROM assets
            LEFT JOIN categories ON categories.id = assets.category_id
            WHERE assets.deleted_at IS NULL AND assets.asset_type != 'consumable'
              AND assets.status != 'maintenance'
              AND (
                  UPPER(assets.name) LIKE ? ESCAPE '\\'
                  OR UPPER(assets.asset_id) LIKE ? ESCAPE '\\'
                  OR UPPER(assets.barcode_id) LIKE ? ESCAPE '\\'
              )
            ORDER BY assets.name
            LIMIT ?
            """,
            (like, like, like, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT assets.id, assets.asset_id, assets.name, assets.status,
                   categories.name AS category
            FROM assets
            LEFT JOIN categories ON categories.id = assets.category_id
            WHERE assets.deleted_at IS NULL AND assets.asset_type != 'consumable'
              AND assets.status != 'maintenance'
            ORDER BY assets.name
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def sweep_expired_reservations():
    """I-usab ang mga 'scheduled' nga row nga nangagi na sa 'expired' -
    naay kaugalingong koneksyon, naa sa iskedyul (app.py)."""
    from database import get_db_connection

    conn = get_db_connection()
    try:
        cursor = conn.execute(
            "UPDATE reservations SET status = 'expired' WHERE status = 'scheduled' AND end_at < datetime('now', 'localtime')"
        )
        conn.commit()
        if cursor.rowcount:
            logger.info(f"Expired {cursor.rowcount} past-due reservation(s)")
    except Exception:
        conn.rollback()
        logger.exception("Failed to sweep expired reservations")
    finally:
        conn.close()
