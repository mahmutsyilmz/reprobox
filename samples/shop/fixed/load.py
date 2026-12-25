"""Create the database and fill it from a JSON list of products."""

import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

with closing(sqlite3.connect(os.environ["DB_PATH"])) as db:
    db.execute("CREATE TABLE products (sku TEXT PRIMARY KEY, reserved INTEGER NOT NULL)")
    db.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, sku TEXT, qty INTEGER, state TEXT)")
    products = json.loads(Path(sys.argv[1]).read_text("utf-8"))
    db.executemany("INSERT INTO products VALUES (?, 0)", [(item["sku"],) for item in products])
    db.commit()
