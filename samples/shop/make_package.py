"""Write shop.repro: the three steps that matter, buried in ordinary traffic."""

import json
import random
import sys
from pathlib import Path

import yaml

STEPS = 200
CREATE, CANCEL, PAY = 41, 118, STEPS  # positions of the steps that matter
TARGET = "SKU-137"


def products(rng):
    colours = ["red", "green", "blue", "black", "white"]
    return [
        {
            "sku": f"SKU-{number:03}",
            "name": f"{rng.choice(colours)} item {number}",
            "price": rng.randrange(100, 9999) / 100,
            "tags": rng.sample(colours, 2),
        }
        for number in range(300)
    ]


def steps(rng):
    others = [f"SKU-{number:03}" for number in range(300) if f"SKU-{number:03}" != TARGET]
    unfinished = []

    def create(name, sku):
        call = {"method": "POST", "path": "/orders", "json": {"sku": sku, "qty": rng.randint(1, 5)}}
        return {"id": name, "http": call, "save": {f"order_{name}": "$.id"}}

    def finish(name, order, action):
        path = "/orders/${order_" + order + "}/" + action
        return {"id": name, "http": {"method": "POST", "path": path}}

    for position in range(1, STEPS + 1):
        name = f"s{position:03}"
        if position == CREATE:
            yield create(name, TARGET)
        elif position == CANCEL:
            yield finish(name, f"s{CREATE:03}", "cancel")
        elif position == PAY:
            yield finish(name, f"s{CREATE:03}", "pay")
        elif unfinished and rng.random() < 0.4:
            order = unfinished.pop(rng.randrange(len(unfinished)))
            yield finish(name, order, rng.choice(["pay", "cancel"]))
        elif rng.random() < 0.3:
            path = f"/products/{rng.choice([*others, TARGET])}"
            yield {"id": name, "http": {"method": "GET", "path": path}}
        else:
            unfinished.append(name)
            yield create(name, rng.choice(others))


def main(target):
    rng = random.Random(7)
    seed = products(rng)
    last = f"s{PAY:03}"
    package = {
        "format": 1,
        "name": "shop",
        "app": {
            "start": ["python", "app.py"],
            "ready": {"http": "/health"},
            "env": {"PORT": "${PORT}", "DB_PATH": "${WORK}/shop.db"},
        },
        "files": ["seed/products.json"],
        "setup": [["python", "load.py", "${WORK}/seed/products.json"]],
        "steps": list(steps(rng)),
        "failure": [
            {"step": last, "status": 500},
            {"log_matches": "ValueError: negative reservation"},
        ],
        "expect": [{"step": last, "status": 409}],
    }
    (target / "seed").mkdir(parents=True, exist_ok=True)
    text = json.dumps(seed, indent=2) + "\n"
    (target / "seed" / "products.json").write_text(text, "utf-8", newline="\n")
    text = yaml.safe_dump(package, sort_keys=False, width=1000)
    (target / "repro.yaml").write_text(text, "utf-8", newline="\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "shop.repro")
