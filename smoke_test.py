"""Real end-to-end test against Earth Engine (needs a login, so it is run by hand, not in CI).

    python smoke_test.py

Runs both public functions on greater Casablanca and prints the results (without the long
tile URLs). Takes a few minutes: each call samples points, trains and tests a model on
Earth Engine's servers.
"""
import json
import time

from earth_engine import init_earth_engine, run_change, run_pipeline

# The Casablanca test box (includes some sea, which the pipeline removes automatically)
CASABLANCA = {"type": "Polygon",
              "coordinates": [[[-7.85, 33.40], [-7.30, 33.40], [-7.30, 33.75],
                               [-7.85, 33.75], [-7.85, 33.40]]]}


def show(title, result):
    hidden = {k: "<tile url>" for k in result if k.startswith("tile_url")}
    print(f"\n=== {title} ===")
    print(json.dumps({**result, **hidden, "legend": "<6 classes>"}, indent=2))


if __name__ == "__main__":
    init_earth_engine()

    start = time.time()
    single = run_pipeline(CASABLANCA, 2021, "Random Forest")
    show(f"run_pipeline 2021 ({time.time() - start:.0f} s)", single)

    start = time.time()
    change = run_change(CASABLANCA, 2014, 2023, "Random Forest")
    show(f"run_change 2014 -> 2023 ({time.time() - start:.0f} s)", change)
