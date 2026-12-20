"""Shared active asset lookup for inventory, checkout and returns."""
from utils.validators import decimal_scan_hex_suffix


def scan_query(code, *, category=False):
    # Separate probes let SQLite use each expression index even with a
    # deleted_at index. Preserve the first asset in ID order on collisions.
    probes = """
        SELECT id FROM assets WHERE upper(barcode_id) = upper(?) AND deleted_at IS NULL
        UNION ALL
        SELECT id FROM assets WHERE upper(rfid_id) = upper(?) AND deleted_at IS NULL
    """
    params = [code, code]
    suffix = decimal_scan_hex_suffix(code)
    if suffix is not None:
        probes += """
            UNION ALL
            SELECT id FROM assets WHERE substr(upper(rfid_id), -6) = ?
            AND deleted_at IS NULL AND rfid_id IS NOT NULL
        """
        params.append(suffix)
    select = ("SELECT assets.*, categories.name AS category FROM assets "
              "LEFT JOIN categories ON assets.category_id = categories.id"
              if category else "SELECT assets.* FROM assets")
    return f"{select} WHERE assets.id = (SELECT min(id) FROM ({probes}))", params


def scanned_asset(conn, code, *, category=False):
    return conn.execute(*scan_query(code, category=category)).fetchone()
