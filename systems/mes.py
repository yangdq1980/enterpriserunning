"""MES 系统：设备 / 工单 / 设备事件。本地 SQLite + REST API（端口5103）。"""
import simclock
from db import connect, rows_as_dicts
from http_util import Router
from config import MES_DB
from catalog import MACHINES


def init_db():
    conn = connect(MES_DB)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS machines(
        id INTEGER PRIMARY KEY, name TEXT, mtype TEXT,
        capacity_per_hour REAL, status TEXT, available_from REAL);
    CREATE TABLE IF NOT EXISTS work_orders(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER, machine_id INTEGER, product_id INTEGER, qty INTEGER,
        est_min REAL, start_min REAL, end_min REAL, status TEXT);
    CREATE TABLE IF NOT EXISTS machine_events(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        machine_id INTEGER, event_type TEXT, ts REAL, note TEXT);
    CREATE INDEX IF NOT EXISTS idx_wo_status ON work_orders(status);
    CREATE INDEX IF NOT EXISTS idx_ev_machine ON machine_events(machine_id);
    """)
    conn.execute("DELETE FROM machines")
    t = simclock.now_abs()
    conn.executemany(
        "INSERT INTO machines(id,name,mtype,capacity_per_hour,status,available_from)"
        " VALUES(?,?,?,?,'idle',?)",
        [(m[0], m[1], m[2], m[3], t) for m in MACHINES])
    conn.commit()
    conn.close()


def build_router():
    r = Router()

    @r.get(r"/health")
    def _health(p, d, q):
        return {"status": "ok", "system": "MES"}

    @r.get(r"/machines")
    def _machines(p, d, q):
        conn = connect(MES_DB)
        rows = rows_as_dicts(conn.execute("SELECT * FROM machines"))
        conn.close()
        return {"machines": rows}

    @r.get(r"/work_orders")
    def _wo(p, d, q):
        status = q.get("status")
        conn = connect(MES_DB)
        if status:
            rows = rows_as_dicts(conn.execute(
                "SELECT * FROM work_orders WHERE status=? ORDER BY start_min", (status,)))
        else:
            rows = rows_as_dicts(conn.execute(
                "SELECT * FROM work_orders ORDER BY start_min"))
        conn.close()
        return {"work_orders": rows}

    @r.post(r"/work_orders")
    def _create_wo(p, d, q):
        conn = connect(MES_DB)
        cur = conn.execute(
            "INSERT INTO work_orders(order_id,machine_id,product_id,qty,est_min,start_min,end_min,status)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (d["order_id"], d["machine_id"], d["product_id"], d["qty"],
             d["est_min"], d["start_min"], d["end_min"], d.get("status", "planned")))
        wo_id = cur.lastrowid
        conn.commit()
        conn.close()
        return {"work_order_id": wo_id, "created": True}

    @r.patch(r"/work_orders/(?P<id>\d+)")
    def _patch_wo(p, d, q):
        wo_id = int(p["id"])
        conn = connect(MES_DB)
        if "status" in d:
            conn.execute("UPDATE work_orders SET status=? WHERE id=?", (d["status"], wo_id))
        conn.commit()
        conn.close()
        return {"updated": wo_id}

    @r.patch(r"/machines/(?P<id>\d+)")
    def _patch_machine(p, d, q):
        mid = int(p["id"])
        conn = connect(MES_DB)
        if "status" in d:
            conn.execute("UPDATE machines SET status=? WHERE id=?", (d["status"], mid))
        if "available_from" in d:
            conn.execute("UPDATE machines SET available_from=? WHERE id=?",
                         (float(d["available_from"]), mid))
        conn.commit()
        conn.close()
        return {"updated": mid}

    @r.post(r"/events")
    def _event(p, d, q):
        conn = connect(MES_DB)
        cur = conn.execute(
            "INSERT INTO machine_events(machine_id,event_type,ts,note) VALUES(?,?,?,?)",
            (d["machine_id"], d["event_type"], simclock.now_abs(), d.get("note", "")))
        eid = cur.lastrowid
        conn.commit()
        conn.close()
        return {"event_id": eid}

    @r.get(r"/events")
    def _events(p, d, q):
        conn = connect(MES_DB)
        rows = rows_as_dicts(conn.execute(
            "SELECT * FROM machine_events ORDER BY id DESC LIMIT 50"))
        conn.close()
        return {"events": rows}

    @r.get(r"/snapshot")
    def _snapshot(p, d, q):
        conn = connect(MES_DB)
        machines = rows_as_dicts(conn.execute("SELECT * FROM machines"))
        work_orders = rows_as_dicts(conn.execute(
            "SELECT * FROM work_orders ORDER BY start_min"))
        events = rows_as_dicts(conn.execute(
            "SELECT * FROM machine_events ORDER BY id DESC LIMIT 30"))
        conn.close()
        return {"machines": machines, "work_orders": work_orders, "events": events}

    return r
