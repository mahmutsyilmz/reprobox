"""Print the average unit price of a sales file with `sku,total,quantity` lines."""

import csv
import sys
from pathlib import Path

prices = []
with Path(sys.argv[1]).open(encoding="utf-8", newline="") as sales:
    for _sku, total, quantity in csv.reader(sales):
        if int(quantity) == 0:
            continue
        prices.append(float(total) / int(quantity))

print(f"{len(prices)} lines, average unit price {sum(prices) / max(len(prices), 1):.2f}")
