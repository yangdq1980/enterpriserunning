"""ERP 系统：订单 / 产品 / BOM / 客户。本地 SQLite + REST API（端口5101）。"""
import random
from db import connect, rows_as_dicts
from http_util import Router
from config import ERP_DB
from catalog import PRODUCTS, MATERIALS, CUSTOMERS
import simclock

ORDERS_INITIAL = 8  # 初始订单数


def init_db():
    conn = connect(ERP_DB)
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS customers(
        id INTEGER PRIMARY KEY, name TEXT);
    CREATE TABLE IF NOT EXISTS products(
        id INTEGER PRIMARY KEY, sku TEXT, name TEXT,
        std_min_per_unit REAL, req_type TEXT);
    CREATE TABLE IF NOT EXISTS bom(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER, material_id INTEGER, qty_per_unit REAL);
    CREATE TABLE IF NOT EXISTS orders(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        customer_id INTEGER, product_id INTEGER, qty INTEGER,
        due_date REAL, priority INTEGER, status TEXT, created_at REAL,
        note TEXT);
    CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);
    """)
    # 种子：客户/产品/BOM
    conn.execute("DELETE FROM customers")
    conn.executemany("INSERT INTO customers(id,name) VALUES(?,?)", CUSTOMERS)
    conn.execute("DELETE FROM products")
    conn.executemany(
        "INSERT INTO products(id,sku,name,std_min_per_unit,req_type) VALUES(?,?,?,?,?)",
        [(p[0], p[1], p[2], p[3], p[4]) for p in PRODUCTS])
    conn.execute("DELETE FROM bom")
    bom_rows = []
    for p in PRODUCTS:
        for (mid, qty) in p[5]:
            bom_rows.append((p[0], mid, qty))
    conn.executemany(
        "INSERT INTO bom(product_id,material_id,qty_per_unit) VALUES(?,?,?)",
        bom_rows)
    # 初始订单
    conn.execute("DELETE FROM orders")
    for _ in range(ORDERS_INITIAL):
        _insert_order(conn, seed=True)
    conn.commit()
    conn.close()


def _insert_order(conn, seed=False, product_id=None, qty=None,
                  due_date=None, priority=None, customer_id=None, note=""):
    pid = product_id or random.randint(1, len(PRODUCTS))
    qty = qty or random.randint(50, 400)
    cid = customer_id or random.randint(1, len(CUSTOMERS))
    prio = priority if priority is not None else random.choice([2, 3, 3, 4, 5])
    created = simclock.now_abs()
    if due_date is None:
        # 交付期：从创建时刻起 200~720 仿真分钟
        due_date = created + random.randint(200, 720)
    cur = conn.execute(
        "INSERT INTO orders(customer_id,product_id,qty,due_date,priority,status,created_at,note)"
        " VALUES(?,?,?,?,?,'pending',?,?)",
        (cid, pid, qty, due_date, prio, created, note))
    oid = cur.lastrowid
    return oid


# ---------------- API ----------------
def build_router():
    r = Router()

    @r.get(r"/health")
    def _health(p, d, q):
        return {"status": "ok", "system": "ERP"}

    @r.get(r"/products")
    def _products(p, d, q):
        conn = connect(ERP_DB)
        rows = rows_as_dicts(conn.execute("SELECT * FROM products"))
        conn.close()
        return {"products": rows}

    @r.get(r"/bom")
    def _bom(p, d, q):
        conn = connect(ERP_DB)
        rows = rows_as_dicts(conn.execute("SELECT * FROM bom"))
        conn.close()
        return {"bom": rows}

    @r.get(r"/orders")
    def _orders(p, d, q):
        status = q.get("status")
        conn = connect(ERP_DB)
        if status:
            rows = rows_as_dicts(conn.execute(
                "SELECT * FROM orders WHERE status=? ORDER BY created_at", (status,)))
        else:
            rows = rows_as_dicts(conn.execute(
                "SELECT * FROM orders ORDER BY created_at DESC"))
        conn.close()
        return {"orders": rows, "count": len(rows)}

    @r.post(r"/orders")
    def _create(p, d, q):
        conn = connect(ERP_DB)
        oid = _insert_order(
            conn,
            product_id=int(d.get("product_id")) if d.get("product_id") else None,
            qty=int(d["qty"]) if d.get("qty") else None,
            due_date=float(d["due_date"]) if d.get("due_date") else None,
            priority=int(d["priority"]) if d.get("priority") is not None else None,
            customer_id=int(d["customer_id"]) if d.get("customer_id") else None,
            note=d.get("note", ""))
        row = rows_as_dicts(conn.execute("SELECT * FROM orders WHERE id=?", (oid,)))[0]
        conn.close()
        return {"order": row, "created": True}

    @r.patch(r"/orders/(?P<id>\d+)")
    def _patch(p, d, q):
        oid = int(p["id"])
        conn = connect(ERP_DB)
        if "status" in d:
            conn.execute("UPDATE orders SET status=? WHERE id=?", (d["status"], oid))
        if "note" in d:
            conn.execute("UPDATE orders SET note=? WHERE id=?", (d["note"], oid))
        conn.commit()
        conn.close()
        return {"updated": oid}

    @r.get(r"/snapshot")
    def _snapshot(p, d, q):
        conn = connect(ERP_DB)
        products = rows_as_dicts(conn.execute("SELECT * FROM products"))
        bom = rows_as_dicts(conn.execute("SELECT * FROM bom"))
        customers = rows_as_dicts(conn.execute("SELECT * FROM customers"))
        orders = rows_as_dicts(conn.execute("SELECT * FROM orders"))
        conn.close()
        return {"products": products, "bom": bom,
                "customers": customers, "orders": orders}

    return r
