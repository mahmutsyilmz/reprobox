"""Write rates.repro: one null in a 40-field upstream answer makes the last step crash."""

import random
import sys
from pathlib import Path

import yaml

FIELDS = 40


def answer(rng, rate):
    names = [f"field_{number:02}" for number in range(1, FIELDS)]
    fields = {name: rng.choice([rng.randrange(1000), "text", True, None]) for name in names}
    entries = [*fields.items()]
    entries.insert(rng.randrange(FIELDS), ("rate", rate))
    return dict(entries)


def main(target):
    rng = random.Random(7)
    healthy = ["eur", "gbp", "chf", "jpy"]
    routes = [
        {"method": "GET", "path": f"/{name}", "json": answer(rng, rng.randrange(100, 9999) / 100)}
        for name in healthy
    ]
    routes.insert(2, {"method": "GET", "path": "/usd", "json": answer(rng, None)})
    currencies = [rng.choice(healthy) for _ in range(9)] + ["usd"]
    steps = [
        {
            "id": f"s{number:02}",
            "http": {
                "method": "GET",
                "path": f"/price?currency={currency}&amount={rng.randint(1, 50)}",
            },
        }
        for number, currency in enumerate(currencies, 1)
    ]
    package = {
        "format": 1,
        "name": "rates",
        "app": {
            "start": ["node", "server.js"],
            "ready": {"http": "/health"},
            "env": {"PORT": "${PORT}", "RATES_URL": "${mock.rates}"},
        },
        "mocks": {"rates": routes},
        "steps": steps,
        "failure": [{"log_matches": "TypeError: Cannot read properties of null"}],
        "expect": [{"step": "s10", "status": 502}],
    }
    target.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(package, sort_keys=False, width=1000)
    (target / "repro.yaml").write_text(text, "utf-8", newline="\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "rates.repro")
