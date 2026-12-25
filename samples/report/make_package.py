"""Write report.repro: 5000 sales lines, one of them with quantity 0."""

import random
import sys
from pathlib import Path

import yaml

LINES = 5000


def main(target):
    rng = random.Random(7)
    lines = [
        f"SKU-{rng.randrange(1000):03},{rng.randrange(100, 99999) / 100},{rng.randint(1, 40)}\n"
        for _ in range(LINES)
    ]
    lines[rng.randrange(LINES)] = "SKU-404,19.99,0\n"
    package = {
        "format": 1,
        "name": "report",
        "files": ["sales.csv"],
        "steps": [{"id": "report", "run": ["python", "report.py", "${WORK}/sales.csv"]}],
        "failure": [
            {"step": "report", "exit_code": 1},
            {"log_matches": "ZeroDivisionError"},
        ],
        "expect": [{"step": "report", "exit_code": 0}],
    }
    target.mkdir(parents=True, exist_ok=True)
    (target / "sales.csv").write_text("".join(lines), "utf-8", newline="\n")
    text = yaml.safe_dump(package, sort_keys=False, width=1000)
    (target / "repro.yaml").write_text(text, "utf-8", newline="\n")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent / "report.repro")
