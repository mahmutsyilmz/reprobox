"""A tiny shop. Orders reserve stock; paying or cancelling releases the reservation."""

import json
import os
import sqlite3
import traceback
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import TCPServer

DB_PATH = os.environ["DB_PATH"]


def create_order(db, sku, qty):
    if db.execute("SELECT 1 FROM products WHERE sku = ?", (sku,)).fetchone() is None:
        return 404, {"error": "no such product"}
    db.execute("UPDATE products SET reserved = reserved + ? WHERE sku = ?", (qty, sku))
    order = db.execute("INSERT INTO orders (sku, qty, state) VALUES (?, ?, 'open')", (sku, qty))
    return 201, {"id": order.lastrowid}


def release(db, order_id, state):
    order = db.execute("SELECT sku, qty, state FROM orders WHERE id = ?", (order_id,)).fetchone()
    if order is None:
        return 404, {"error": "no such order"}
    sku, qty, current = order
    if current != "open":
        return 409, {"error": f"order is already {current}"}
    reserved = db.execute("SELECT reserved FROM products WHERE sku = ?", (sku,)).fetchone()[0]
    if reserved - qty < 0:
        raise ValueError("negative reservation")
    db.execute("UPDATE products SET reserved = reserved - ? WHERE sku = ?", (qty, sku))
    db.execute("UPDATE orders SET state = ? WHERE id = ?", (state, order_id))
    return 200, {"id": order_id, "state": state}


def route(db, method, path, body):
    match (method, path.strip("/").split("/")):
        case "GET", ["health"]:
            return 200, {"ok": True}
        case "GET", ["products", sku]:
            row = db.execute("SELECT reserved FROM products WHERE sku = ?", (sku,)).fetchone()
            return (200, {"sku": sku, "reserved": row[0]}) if row else (404, {"error": "unknown"})
        case "POST", ["orders"]:
            return create_order(db, body["sku"], body["qty"])
        case "POST", ["orders", order_id, "pay"]:
            return release(db, int(order_id), "paid")
        case "POST", ["orders", order_id, "cancel"]:
            return release(db, int(order_id), "cancelled")
    return 404, {"error": "no such page"}


class Handler(BaseHTTPRequestHandler):
    def answer(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with closing(sqlite3.connect(DB_PATH)) as db:
            try:
                body = json.loads(raw or b"null")
                status, payload = route(db, self.command, self.path, body)
                db.commit()
            except Exception:
                traceback.print_exc()
                status, payload = 500, {"error": "internal error"}
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = answer  # noqa: N815

    def log_message(self, *args):
        pass


class Server(HTTPServer):
    def server_bind(self):
        # HTTPServer asks DNS for its own name here, which can take over 20 s on macOS.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


if __name__ == "__main__":
    Server(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
