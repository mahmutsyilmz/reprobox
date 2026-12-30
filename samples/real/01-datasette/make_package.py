"""Write datasette.repro: one failing CSV export, buried in ordinary browsing and data.

The bug is https://github.com/simonw/datasette/issues/2214. The failing request is the one from
that report; the tables have the same shape as the reporter's, but every row is made up.
"""

import random
import sys
from pathlib import Path

import yaml

STEPS = 60
EXPORT = 47  # the position of the step that matters
ROWS = 600
UNKNOWN = "- "  # what the reporter's data has for "not stated"; the lookup table lacks it

ROADS = ["ASHBY AV", "SHATTUCK AV", "UNIVERSITY AV", "SACRAMENTO ST", "GILMAN ST", "ALCATRAZ AV"]
VEHICLES = {
    "01": "Passenger Car, Station Wagon",
    "02": "Motorcycle",
    "04": "Bicycle",
    "07": "Sport Utility Vehicle",
    "08": "Minivan",
    "22": "Pickup",
    "25": "Truck Tractor",
    "60": "Pedestrian",
}
SEVERITIES = {1: "Fatal", 2: "Severe Injury", 3: "Visible Injury", 4: "Complaint of Pain"}
WEATHER = ["A", "B", "C", "D"]

SCHEMA = """\
CREATE TABLE vehicle_types (
  code TEXT PRIMARY KEY,
  name TEXT
);
CREATE TABLE severities (
  id INTEGER PRIMARY KEY,
  name TEXT
);
CREATE TABLE collisions (
  CASE_ID INTEGER PRIMARY KEY,
  COLLISION_DATE TEXT,
  PRIMARY_RD TEXT,
  WEATHER_1 TEXT,
  PARTY_COUNT INTEGER,
  COLLISION_SEVERITY INTEGER REFERENCES severities(id),
  CHP_VEHTYPE_AT_FAULT TEXT REFERENCES vehicle_types(code)
);
"""


def sql(rng):
    yield SCHEMA
    for code, name in VEHICLES.items():
        yield f"INSERT INTO vehicle_types VALUES ('{code}', '{name}');\n"
    for number, name in SEVERITIES.items():
        yield f"INSERT INTO severities VALUES ({number}, '{name}');\n"
    for number in range(ROWS):
        date = f"{rng.randint(2015, 2022)}-{rng.randint(1, 12):02}-{rng.randint(1, 28):02}"
        vehicle = UNKNOWN if rng.random() < 0.05 else rng.choice(list(VEHICLES))
        yield (
            f"INSERT INTO collisions VALUES ({7000000 + number}, '{date}', '{rng.choice(ROADS)}', "
            f"'{rng.choice(WEATHER)}', {rng.randint(1, 4)}, {rng.choice(list(SEVERITIES))}, "
            f"'{vehicle}');\n"
        )


def browse(rng):
    road = rng.choice(ROADS).replace(" ", "+")
    return rng.choice(
        [
            "/",
            "/records",
            "/records/collisions",
            f"/records/collisions/{7000000 + rng.randrange(ROWS)}",
            f"/records/collisions?PRIMARY_RD={road}",
            f"/records/collisions.json?_facet=PRIMARY_RD&PRIMARY_RD={road}",
            f"/records/collisions.json?_sort_desc=COLLISION_DATE&_size={rng.randint(5, 100)}",
            f"/records/collisions.csv?_size={rng.randint(5, 100)}",
            "/records/vehicle_types",
            f"/records/vehicle_types/{rng.choice(list(VEHICLES))}",
            "/records/severities.json?_shape=array",
            "/records?sql=select+count(*)+from+collisions",
        ]
    )


def steps(rng):
    for position in range(1, STEPS + 1):
        if position == EXPORT:
            path = (
                "/records/collisions.csv?_facet=PRIMARY_RD&PRIMARY_RD=ASHBY+AV&_labels=on&_size=max"
            )
            yield {"id": "export", "http": {"method": "GET", "path": path}}
        else:
            yield {"id": f"s{position:02}", "http": {"method": "GET", "path": browse(rng)}}


def python(*arguments):
    # uv runs the version of Datasette that the app folder asks for, on every system.
    uv = ["uv", "run", "--isolated", "--no-project", "--python", "3.11"]
    return [*uv, "--with-requirements", "requirements.txt", "python", *arguments]


def main(target):
    rng = random.Random(2214)
    load = (
        "import pathlib, sqlite3, sys; "
        "sqlite3.connect(sys.argv[2]).executescript(pathlib.Path(sys.argv[1]).read_text('utf-8'))"
    )
    serve = ["-m", "datasette", "serve", "${WORK}/records.db", "--port", "${PORT}"]
    package = {
        "format": 1,
        "name": "datasette-csv-labels",
        "source": {"issue": "https://github.com/simonw/datasette/issues/2214"},
        "app": {
            "start": python(*serve),
            "ready": {"http": "/-/versions.json", "timeout": 60},
        },
        "files": ["records.sql"],
        "setup": [python("-c", load, "${WORK}/records.sql", "${WORK}/records.db")],
        "steps": list(steps(rng)),
        # The app answers 200 and breaks off the file; its only trace is this line, which ends
        # there because the failed `assert` has no message.
        "failure": [
            {"step": "export", "status": 200},
            {"log_matches": r"(?m)^Caught this error: \r?$"},
        ],
        # The fixed version writes the unknown value and an empty label.
        "expect": [{"step": "export", "status": 200, "body_contains": f",{UNKNOWN},"}],
    }
    target.mkdir(parents=True, exist_ok=True)
    (target / "records.sql").write_text("".join(sql(rng)), "utf-8", newline="\n")
    text = yaml.safe_dump(package, sort_keys=False, width=1000)
    (target / "repro.yaml").write_text(text, "utf-8", newline="\n")


if __name__ == "__main__":
    here = Path(__file__).parent
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else here / "datasette.repro")
