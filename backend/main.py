"""UG-21 backend API (FastAPI, deployed on Cloud Run).

The frontend sends an area (GeoJSON drawn on the map), a year or two years, and a
classifier. The backend:
  1. checks the request,
  2. returns a cached result from Cloud Storage if the same request was run recently,
  3. otherwise runs Waleed's Earth Engine pipeline and caches the result,
  4. logs the request in Firestore,
  5. returns map tile URLs and accuracy numbers as JSON.

Endpoints
  GET  /              redirects to the interactive API docs (/docs)
  GET  /health        is the service up (used by Cloud Run and the demo)
  GET  /options       classifiers, year range, area limit and legend for the frontend
  POST /classify      one land cover map for one year
  POST /change        land cover change between two years
  GET  /history       most recent requests (from the request log)
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

import earth_engine
from earth_engine import pipeline
from persistence import RequestLog, ResultCache

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("ug21.api")

MAX_VERTICES = 5_000          # rejects huge shapes before they reach Earth Engine
API_VERSION = "1.0"

cache = ResultCache.from_env()
request_log = RequestLog.from_env()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Connect to Earth Engine once when the server starts (skipped in tests)
    if os.environ.get("SKIP_EE_INIT") != "1":
        earth_engine.init_earth_engine()
    logger.info("Backend ready. Cache: %s | Log: %s", cache.backend, request_log.backend)
    yield


app = FastAPI(title="UG-21 Land Cover API", version=API_VERSION, lifespan=lifespan)

# Only the frontend's address should be allowed to call the API from a browser.
# Set ALLOWED_ORIGINS on Cloud Run, e.g. "https://ug21-frontend-xyz.a.run.app".
allowed_origins = [o.strip() for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=allowed_origins,
                   allow_methods=["GET", "POST"], allow_headers=["Content-Type"])


# --------------------------------------------------------------------------------------
# Request bodies
# --------------------------------------------------------------------------------------
class ClassifyRequest(BaseModel):
    area: dict = Field(..., description="GeoJSON Polygon/MultiPolygon, or a Feature wrapping one")
    year: int
    classifier: str = earth_engine.DEFAULT_CLASSIFIER


class ChangeRequest(BaseModel):
    area: dict = Field(..., description="GeoJSON Polygon/MultiPolygon, or a Feature wrapping one")
    year_a: int
    year_b: int
    classifier: str = earth_engine.DEFAULT_CLASSIFIER


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------
def count_vertices(coords) -> int:
    """Number of [x, y] points in a GeoJSON coordinates array of any depth."""
    if isinstance(coords, (list, tuple)) and coords and isinstance(coords[0], (int, float)):
        return 1
    if isinstance(coords, (list, tuple)):
        return sum(count_vertices(c) for c in coords)
    return 0


def _round_coords(coords):
    """Round to 6 decimal places (about 10 cm) so tiny differences don't miss the cache."""
    if isinstance(coords, (int, float)):
        return round(float(coords), 6)
    if isinstance(coords, (list, tuple)):
        return [_round_coords(c) for c in coords]
    return coords


def check_area(area: dict) -> dict:
    """Validate the shape and return just its geometry. Raises ValueError for bad input."""
    geometry = pipeline.validate_geojson(area)
    if count_vertices(geometry["coordinates"]) > MAX_VERTICES:
        raise ValueError(f"Shape is too detailed (more than {MAX_VERTICES:,} points). "
                         "Draw a simpler area.")
    return geometry


def cache_key(endpoint: str, params: dict) -> str:
    """Same request -> same key. The key is a hash, so no coordinates appear in file names."""
    params = {**params, "area": {"type": params["area"]["type"],
                                 "coordinates": _round_coords(params["area"]["coordinates"])}}
    text = json.dumps({"endpoint": endpoint, "v": API_VERSION, **params}, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


def handle(endpoint: str, params: dict, compute) -> dict:
    """Shared flow for /classify and /change: cache -> compute -> cache -> log."""
    start = time.monotonic()
    key = cache_key(endpoint, params)
    summary = {k: v for k, v in params.items() if k != "area"}   # never log the drawn shape
    status, cached, result = 200, False, None
    try:
        result = cache.get(key)
        if result is not None:
            cached = True
        else:
            result = compute()
            cache.put(key, result)
        return {**result, "cached": cached, "request_id": key[:16]}
    except ValueError as err:             # bad input or no data: the user can fix it
        status = 400
        raise HTTPException(status_code=400, detail=str(err))
    except Exception:                     # Earth Engine or network failure: hide internals
        status = 502
        logger.exception("Earth Engine request failed")
        raise HTTPException(status_code=502,
                            detail="The satellite processing service failed. Please try again.")
    finally:
        request_log.record({
            "endpoint": endpoint,
            **summary,
            "status": status,
            "cached": cached,
            "duration_s": round(time.monotonic() - start, 2),
            "area_km2": (result or {}).get("area_km2"),
            "overall_accuracy": ((result or {}).get("accuracy") or {}).get("overall_accuracy"),
            "request_id": key[:16],
        })


# --------------------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------------------
@app.get("/", include_in_schema=False)
def home():
    """Send anyone who opens the base URL to the interactive API docs."""
    return RedirectResponse("/docs")


@app.get("/health")
def health():
    return {"status": "ok", "version": API_VERSION,
            "cache": cache.backend, "log": request_log.backend}


@app.get("/options")
def options():
    """Everything the frontend needs to build its form and legend."""
    return {
        "classifiers": list(earth_engine.CLASSIFIERS),
        "default_classifier": earth_engine.DEFAULT_CLASSIFIER,
        "min_year": pipeline.MIN_YEAR,
        "max_year": pipeline.max_year(),
        "max_area_km2": pipeline.MAX_AREA_KM2,
        "legend": pipeline._legend(),
    }


# Plain `def` (not async): FastAPI runs these in a worker thread, so a 1-3 minute
# Earth Engine call doesn't block other requests such as /health.
@app.post("/classify")
def classify(req: ClassifyRequest):
    try:
        area = check_area(req.area)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    params = {"area": area, "year": req.year, "classifier": req.classifier}
    return handle("classify", params,
                  lambda: earth_engine.run_pipeline(area, req.year, req.classifier))


@app.post("/change")
def change(req: ChangeRequest):
    try:
        area = check_area(req.area)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))
    params = {"area": area, "year_a": req.year_a, "year_b": req.year_b,
              "classifier": req.classifier}
    return handle("change", params,
                  lambda: earth_engine.run_change(area, req.year_a, req.year_b, req.classifier))


@app.get("/history")
def history(limit: int = Query(20, ge=1, le=100)):
    return {"requests": request_log.recent(limit)}
