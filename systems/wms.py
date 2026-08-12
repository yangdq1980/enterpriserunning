"""WMS 系统：物料 / 库存。本地 SQLite + REST API（端口5102）。"""
from db import connect, rows_as_dicts
from http_util import Router
from config import WMS_DB
from catalog import MATERIALS


def init_db():
    conn = connect(WMS_DB)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS materials(
        id INTEGER PRIMARY KEY, name TEXT, unit TEXT);
    CREATE TABLE IF NOT EXISTS inventory(
        material_id INTEGER PRIMARY KEY, qty REAL, updated_at REAL);
    """)
    conn.execute("DELETE FROM materials")
    conn.executemany("INSERT INTO materials(id,name,unit) VALUES(?,?,?)",
                     [(m[0], m[1], m[2]) for m in MATERIALS])
    conn.execute("DELETE FROM inventory")
    import simclock
    t = simclock.now_abs()
    conn.executemany("INSERT INTO inventory(material_id,qty,updated_at) VALUES(?,?,?)",
                     [(m[0], m[3], t) for m in MATERIALS])
    conn.commit()
    conn.close()


def build_router():
    r = Router()

    @r.get(r"/health")
    def _health(p, d, q):
        return {"status": "ok", "system": "WMS"}

    @r.get(r"/materials")
    def _materials(p, d, q):
        conn = connect(WMS_DB)
        rows = rows_as_dicts(conn.execute("SELECT * FROM materials"))
        conn.close()
        return {"materials": rows}

    @r.get(r"/inventory")
    def _inv(p, d, q):
        conn = connect(WMS_DB)
        rows = rows_as_dicts(conn.execute("SELECT * FROM inventory"))
        conn.close()
        return {"inventory": rows}

    @r.patch(r"/inventory/(?P<id>\d+)")
    def _adj(p, d, q):
        mid = int(p["id"])
        conn = connect(WMS_DB)
        import simclock
        if "delta" in d:
            conn.execute("UPDATE inventory SET qty=qty+?, updated_at=? WHERE material_id=?",
                         (float(d["delta"]), simclock.now_abs(), mid))
        elif "qty" in d:
            conn.execute("UPDATE inventory SET qty=?, updated_at=? WHERE material_id=?",
                         (float(d["qty"]), simclock.now_abs(), mid))
        conn.commit()
        row = rows_as_dicts(conn.execute(
            "SELECT * FROM inventory WHERE material_id=?", (mid,)))[0]
        conn.close()
        return {"inventory": row}

    @r.get(r"/snapshot")
    def _snapshot(p, d, q):
        conn = connect(WMS_DB)
        materials = rows_as_dicts(conn.execute("SELECT * FROM materials"))
        inventory = rows_as_dicts(conn.execute("SELECT * FROM inventory"))
        conn.close()
        return {"materials": materials, "inventory": inventory}

    return r
