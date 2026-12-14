"""Backend API tests. Earth Engine is replaced by a fake, so no login is needed and
GitHub Actions can run these on every push:
    pytest tests/
"""
import os

os.environ["SKIP_EE_INIT"] = "1"          # don't connect to Earth Engine in tests
os.environ.pop("RESULTS_BUCKET", None)    # use the in-memory cache
os.environ.pop("FIRESTORE_COLLECTION", None)

import pytest
from fastapi.testclient import TestClient

import earth_engine
import main

SQUARE = {"type": "Polygon",
          "coordinates": [[[-7.8, 33.4], [-7.3, 33.4], [-7.3, 33.7], [-7.8, 33.7], [-7.8, 33.4]]]}

FAKE_RESULT = {"year": 2021, "classifier": "Random Forest", "area_km2": 1500.0,
               "scenes_used": 30, "tile_url": "https://example/{z}/{x}/{y}", "legend": [],
               "accuracy": {"overall_accuracy": 0.85, "kappa": 0.8}}


@pytest.fixture
def client(monkeypatch):
    """Fresh app state per test, with a fake pipeline that counts its calls."""
    calls = {"pipeline": 0, "change": 0}

    def fake_pipeline(area, year, classifier):
        calls["pipeline"] += 1
        earth_engine.pipeline.validate_year(year)          # keep the real input checks
        earth_engine.pipeline.validate_classifier(classifier)
        return {**FAKE_RESULT, "year": year, "classifier": classifier}

    def fake_change(area, year_a, year_b, classifier):
        calls["change"] += 1
        if year_a == year_b:
            raise ValueError("Choose two different years.")
        return {"year_a": year_a, "year_b": year_b, "classifier": classifier,
                "area_km2": 1500.0, "changed_km2": 12.5, "transitions": [],
                "accuracy": {"overall_accuracy": 0.85}}

    monkeypatch.setattr(earth_engine, "run_pipeline", fake_pipeline)
    monkeypatch.setattr(earth_engine, "run_change", fake_change)
    monkeypatch.setattr(main, "cache", main.ResultCache())
    monkeypatch.setattr(main, "request_log", main.RequestLog())
    with TestClient(main.app) as c:
        c.calls = calls
        yield c


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_home_redirects_to_docs(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307
    assert r.headers["location"] == "/docs"


def test_options_lists_classifiers_and_legend(client):
    body = client.get("/options").json()
    assert "Random Forest" in body["classifiers"]
    assert len(body["legend"]) == 6
    assert body["max_area_km2"] == earth_engine.pipeline.MAX_AREA_KM2


def test_classify_returns_result(client):
    r = client.post("/classify", json={"area": SQUARE, "year": 2021})
    assert r.status_code == 200
    body = r.json()
    assert body["tile_url"].startswith("https://")
    assert body["cached"] is False


def test_same_request_comes_from_cache(client):
    client.post("/classify", json={"area": SQUARE, "year": 2021})
    r = client.post("/classify", json={"area": SQUARE, "year": 2021})
    assert r.json()["cached"] is True
    assert client.calls["pipeline"] == 1        # Earth Engine only ran once


def test_different_year_is_not_cached(client):
    client.post("/classify", json={"area": SQUARE, "year": 2021})
    r = client.post("/classify", json={"area": SQUARE, "year": 2020})
    assert r.json()["cached"] is False


def test_leaflet_feature_is_accepted(client):
    feature = {"type": "Feature", "properties": {}, "geometry": SQUARE}
    assert client.post("/classify", json={"area": feature, "year": 2021}).status_code == 200


@pytest.mark.parametrize("body", [
    {"area": {"type": "Point", "coordinates": [-7.5, 33.5]}, "year": 2021},   # not an area
    {"area": SQUARE, "year": 2010},                                         # before Landsat 8
    {"area": SQUARE, "year": 2021, "classifier": "SVM"},                    # unknown model
])
def test_bad_input_gives_400(client, body):
    r = client.post("/classify", json=body)
    assert r.status_code == 400
    assert r.json()["detail"]                    # a message the frontend can show


def test_missing_field_gives_422(client):
    assert client.post("/classify", json={"area": SQUARE}).status_code == 422


def test_too_many_points_rejected_before_earth_engine(client):
    ring = [[-7.8 + i * 1e-5, 33.4] for i in range(main.MAX_VERTICES + 10)] + [[-7.8, 33.4]]
    r = client.post("/classify", json={"area": {"type": "Polygon", "coordinates": [ring]},
                                       "year": 2021})
    assert r.status_code == 400
    assert client.calls["pipeline"] == 0


def test_change_endpoint(client):
    r = client.post("/change", json={"area": SQUARE, "year_a": 2014, "year_b": 2023})
    assert r.status_code == 200
    assert r.json()["changed_km2"] == 12.5


def test_change_same_year_gives_400(client):
    r = client.post("/change", json={"area": SQUARE, "year_a": 2021, "year_b": 2021})
    assert r.status_code == 400


def test_earth_engine_failure_gives_502_without_internals(client, monkeypatch):
    def broken(*args):
        raise RuntimeError("secret internal details")
    monkeypatch.setattr(earth_engine, "run_pipeline", broken)
    r = client.post("/classify", json={"area": SQUARE, "year": 2021})
    assert r.status_code == 502
    assert "secret" not in r.text


def test_history_logs_requests_without_the_shape(client):
    client.post("/classify", json={"area": SQUARE, "year": 2021})
    client.post("/classify", json={"area": SQUARE, "year": 2021})
    entries = client.get("/history").json()["requests"]
    assert len(entries) == 2
    assert entries[0]["cached"] is True           # newest first
    assert "area" not in entries[0]               # no drawn shape stored


def test_cache_expires(monkeypatch):
    cache = main.ResultCache(max_age_hours=0)
    cache.put("k", {"x": 1})
    assert cache.get("k") is None
