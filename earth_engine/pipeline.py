"""
UG-21 Earth Engine land cover pipeline.

Cloud-based version of Ouchra et al. (2023), "Machine Learning Algorithms for Satellite
Image Classification Using Google Earth Engine and Landsat Satellite Data: Morocco Case
Study", IEEE Access. Author of this module: Waleed Khalid.

What it does, for any area a user draws:
  1. Pre-processing   Landsat 8 Collection 2 Level-2, QA_PIXEL cloud mask, scale factors,
                      yearly median composite, ocean removed
  2. Features         surface reflectance bands + NDVI, MNDWI, BSI, NDBI (as in the paper)
  3. Labels           sampled automatically from ESA WorldCover 2021 (the paper placed
                      points by hand, which cannot work for "any area")
  4. Classification   Minimum Distance or Random Forest (the paper's two best), 80/20 split
  5. Accuracy         confusion matrix, overall accuracy, kappa, producer's/user's accuracy
  6. Change           classify two years, smooth, compare pixel by pixel, area per change

The backend only needs two functions:
    run_pipeline(geojson, year, classifier)          -> one classified map + accuracy
    run_change(geojson, year_a, year_b, classifier)  -> two maps + change map + change table
Both return plain JSON-serialisable dicts. All heavy computation runs on Earth Engine's
servers; only small results (tile URLs and numbers) come back.
"""
from __future__ import annotations

import datetime
import math
import os

import ee

# --------------------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------------------
PROJECT = os.environ.get("EE_PROJECT", "in3046-ug-21")

CLASS_NAMES = ["Water", "Built-up", "Cropped", "Forest", "Barren", "Sand"]
PALETTE = ["1f4fff", "e31a1c", "7cff3f", "0b6623", "8b5a2b", "e8d36b"]   # map/legend colours
NUM_CLASSES = len(CLASS_NAMES)

# ESA WorldCover class -> our class code. Bare ground (60) is split into barren/sand below.
WORLDCOVER_FROM = [80, 50, 40, 10, 60]   # water, built-up, cropland, tree cover, bare
WORLDCOVER_TO = [0, 1, 2, 3, 4]
SAND_RED_THRESHOLD = 0.25                # bare pixels brighter than this in red = sand
LABEL_YEAR = 2021                        # WorldCover v200 describes 2021, so we train on 2021

SR_BANDS = ["SR_B2", "SR_B3", "SR_B4", "SR_B5", "SR_B6", "SR_B7"]   # blue..SWIR2
INDICES = ["NDVI", "MNDWI", "BSI", "NDBI"]
FEATURES = SR_BANDS + INDICES

POINTS_PER_CLASS = 150       # labelled points per class for each request
MAX_SCENE_CLOUD = 40         # skip Landsat scenes that are more than 40% cloud
MAX_AREA_KM2 = 10_000        # risk mitigation from the proposal: keep requests small and fast
MIN_YEAR = 2014              # first full year of Landsat 8 data
SEED = 42

CLASS_VIS = {"min": 0, "max": NUM_CLASSES - 1, "palette": PALETTE}
CHANGE_VIS = {"palette": ["ff00ff"]}     # changed pixels shown in magenta

CLASSIFIERS = {
    # the paper's best classifier (straight-line distance to each class average)
    "Minimum Distance": lambda: ee.Classifier.minimumDistance(),
    # same idea, but distance accounts for how spread out each class is
    "Minimum Distance (Mahalanobis)": lambda: ee.Classifier.minimumDistance(metric="mahalanobis"),
    # majority vote of 100 decision trees (the paper's second best)
    "Random Forest": lambda: ee.Classifier.smileRandomForest(numberOfTrees=100, seed=SEED),
}
DEFAULT_CLASSIFIER = "Random Forest"


# --------------------------------------------------------------------------------------
# Connecting to Earth Engine
# --------------------------------------------------------------------------------------
_initialised = False


def init_earth_engine(project: str = PROJECT) -> None:
    """Connect to Earth Engine under our Cloud project. Call once at backend start-up.

    On Cloud Run (K_SERVICE is set automatically there) we sign in as the service account
    the service runs as - no key file needed. Anywhere else (laptop, Colab) we use the
    login saved by ee.Authenticate().
    """
    global _initialised
    if _initialised:
        return
    if os.environ.get("K_SERVICE"):
        import google.auth
        credentials, _ = google.auth.default(scopes=[
            "https://www.googleapis.com/auth/earthengine",
            "https://www.googleapis.com/auth/cloud-platform",
        ])
        ee.Initialize(credentials, project=project)
    else:
        ee.Initialize(project=project)
    _initialised = True


# --------------------------------------------------------------------------------------
# Input checks (pure Python - no Earth Engine needed, so they run in CI)
# --------------------------------------------------------------------------------------
def max_year() -> int:
    return datetime.date.today().year


def validate_geojson(geojson: dict) -> dict:
    """Accept a GeoJSON Polygon/MultiPolygon geometry, or a Feature wrapping one
    (Leaflet.draw returns Features). Returns the geometry dict."""
    if not isinstance(geojson, dict):
        raise ValueError("Area must be a GeoJSON object.")
    if geojson.get("type") == "Feature":
        geojson = geojson.get("geometry") or {}
    if geojson.get("type") not in ("Polygon", "MultiPolygon"):
        raise ValueError("Area must be a GeoJSON Polygon or MultiPolygon.")
    if not geojson.get("coordinates"):
        raise ValueError("Area has no coordinates.")
    return geojson


def validate_year(year) -> int:
    if isinstance(year, bool) or not isinstance(year, int):
        raise ValueError("Year must be a whole number.")
    if not MIN_YEAR <= year <= max_year():
        raise ValueError(f"Year must be between {MIN_YEAR} and {max_year()}.")
    return year


def validate_classifier(name: str) -> str:
    if name not in CLASSIFIERS:
        raise ValueError(f"Unknown classifier '{name}'. Choose one of: {', '.join(CLASSIFIERS)}.")
    return name


# --------------------------------------------------------------------------------------
# 1. Pre-processing
# --------------------------------------------------------------------------------------
CLOUD_BITS = (1 << 1) | (1 << 2) | (1 << 3) | (1 << 4)   # dilated cloud, cirrus, cloud, shadow


def mask_and_scale(img: ee.Image) -> ee.Image:
    """Hide cloud/shadow pixels using QA_PIXEL and convert to surface reflectance (0-1)."""
    clear = img.select("QA_PIXEL").bitwiseAnd(CLOUD_BITS).eq(0)
    sr = img.select(SR_BANDS).multiply(0.0000275).add(-0.2)   # Collection 2 scale factors
    return sr.updateMask(clear).copyProperties(img, ["system:time_start"])


def land_only(aoi: ee.Geometry) -> ee.Geometry:
    """Cut the sea out of the user's area. Our training labels only exist on land, so sea
    pixels would otherwise get random classes (this caused 'Forest -> Water' before)."""
    land = (ee.FeatureCollection("USDOS/LSIB_SIMPLE/2017")
            .filterBounds(aoi).geometry(maxError=100).simplify(maxError=500))
    return aoi.intersection(land, maxError=100)


def landsat_composite(aoi: ee.Geometry, year: int):
    """Cloud-free median composite for one year, plus the number of scenes used."""
    col = (ee.ImageCollection("LANDSAT/LC08/C02/T1_L2")
           .filterBounds(aoi)
           .filterDate(f"{year}-01-01", f"{year + 1}-01-01")
           .filter(ee.Filter.lt("CLOUD_COVER", MAX_SCENE_CLOUD))
           .map(mask_and_scale))
    composite = col.median().clip(aoi).setDefaultProjection(crs="EPSG:4326", scale=30)
    return composite, col.size()


# --------------------------------------------------------------------------------------
# 2. Features
# --------------------------------------------------------------------------------------
def add_indices(img: ee.Image) -> ee.Image:
    """Append the paper's four spectral indices as extra bands."""
    blue, red, nir, swir1 = (img.select(b) for b in ("SR_B2", "SR_B4", "SR_B5", "SR_B6"))
    ndvi = img.normalizedDifference(["SR_B5", "SR_B4"]).rename("NDVI")     # vegetation
    mndwi = img.normalizedDifference(["SR_B3", "SR_B6"]).rename("MNDWI")   # water
    ndbi = img.normalizedDifference(["SR_B6", "SR_B5"]).rename("NDBI")     # built-up
    bsi = (swir1.add(red).subtract(nir.add(blue))                           # bare soil
           .divide(swir1.add(red).add(nir.add(blue))).rename("BSI"))
    return img.addBands([ndvi, mndwi, bsi, ndbi])


# --------------------------------------------------------------------------------------
# 3. Labels and sampling
# --------------------------------------------------------------------------------------
def make_labels(img: ee.Image) -> ee.Image:
    """WorldCover -> our 6 classes. Only 'pure' pixels are kept (the 3x3 neighbourhood is a
    single WorldCover class), which removes mixed edge pixels such as shorelines and field
    boundaries that confused the classifiers in our first test. Bright bare ground = sand."""
    wc = ee.ImageCollection("ESA/WorldCover/v200").first().select("Map")
    pure = wc.reduceNeighborhood(reducer=ee.Reducer.countDistinct(),
                                 kernel=ee.Kernel.square(radius=30, units="meters")).eq(1)
    label = wc.remap(WORLDCOVER_FROM, WORLDCOVER_TO).updateMask(pure)
    sand = label.eq(4).And(img.select("SR_B4").gt(SAND_RED_THRESHOLD))
    return label.where(sand, 5).rename("landcover")


def stratified_points(img: ee.Image, aoi: ee.Geometry, points_per_class: int = POINTS_PER_CLASS):
    """Same number of labelled points per class, with all feature values attached."""
    return (img.addBands(make_labels(img))
            .stratifiedSample(numPoints=points_per_class, classBand="landcover", region=aoi,
                              scale=30, seed=SEED, tileScale=16, geometries=False))


# --------------------------------------------------------------------------------------
# 4-5. Training and accuracy
# --------------------------------------------------------------------------------------
def train_model(aoi: ee.Geometry, classifier: str):
    """Train on the LABEL_YEAR composite (the year our labels describe) and test on a
    held-back 20%. Returns (model, error matrix, point collection, scenes used)."""
    composite, n_scenes = landsat_composite(aoi, LABEL_YEAR)
    feats = add_indices(composite)
    points = stratified_points(feats, aoi).randomColumn("random", SEED)
    train = points.filter(ee.Filter.lt("random", 0.8))
    test = points.filter(ee.Filter.gte("random", 0.8))
    model = CLASSIFIERS[classifier]().train(train, "landcover", FEATURES)
    # order=... keeps the matrix 6x6 even if an area has no forest, sand, etc.
    matrix = test.classify(model).errorMatrix("landcover", "classification",
                                              list(range(NUM_CLASSES)))
    return model, matrix, train, test, points, n_scenes


def _accuracy_dict(matrix, train, test, points, n_scenes) -> ee.Dictionary:
    """Everything about accuracy in one server-side dictionary, fetched in one round trip."""
    return ee.Dictionary({
        "overall_accuracy": matrix.accuracy(),
        "kappa": matrix.kappa(),
        "confusion_matrix": matrix.array(),
        "producers_accuracy": matrix.producersAccuracy(),
        "users_accuracy": matrix.consumersAccuracy(),
        "train_points": train.size(),
        "test_points": test.size(),
        "points_per_class": points.aggregate_histogram("landcover"),
        "training_scenes": n_scenes,
    })


def _clean(value):
    """Make Earth Engine output JSON-safe: NaN -> None (e.g. accuracy of an absent class)."""
    if isinstance(value, float):
        return None if math.isnan(value) or math.isinf(value) else value
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    return value


def _format_accuracy(acc: dict) -> dict:
    """Flatten Earth Engine arrays and name per-class values."""
    producers = [row[0] for row in acc["producers_accuracy"]]   # n x 1 -> list
    users = acc["users_accuracy"][0]                             # 1 x n -> list
    per_class = {str(i): 0 for i in range(NUM_CLASSES)}
    per_class.update({str(int(float(k))): v for k, v in acc["points_per_class"].items()})
    return _clean({
        "accuracy_year": LABEL_YEAR,
        "overall_accuracy": acc["overall_accuracy"],
        "kappa": acc["kappa"],
        "confusion_matrix": acc["confusion_matrix"],          # rows = actual, cols = predicted
        "producers_accuracy": dict(zip(CLASS_NAMES, producers)),
        "users_accuracy": dict(zip(CLASS_NAMES, users)),
        "points_per_class": {CLASS_NAMES[int(k)]: v for k, v in per_class.items()},
        "train_points": acc["train_points"],
        "test_points": acc["test_points"],
        "training_scenes": acc["training_scenes"],
    })


def _tile_url(image: ee.Image, vis: dict) -> str:
    """Web map tile address for an image. Note: these addresses expire after a while,
    so cache the numbers but request fresh tiles rather than storing old URLs forever."""
    return image.getMapId(vis)["tile_fetcher"].url_format


def _prepare_area(geojson: dict) -> tuple[ee.Geometry, float]:
    """GeoJSON -> land-only Earth Engine geometry, rejecting empty or oversized areas."""
    aoi = land_only(ee.Geometry(validate_geojson(geojson)))
    area_km2 = aoi.area(maxError=100).divide(1e6).getInfo()
    if area_km2 < 1:
        raise ValueError("The selected area contains no land.")
    if area_km2 > MAX_AREA_KM2:
        raise ValueError(f"Area too large ({area_km2:,.0f} km² of land); "
                         f"the limit is {MAX_AREA_KM2:,} km².")
    return aoi, area_km2


def _legend() -> list[dict]:
    return [{"code": i, "name": n, "colour": f"#{c}"} for i, (n, c) in enumerate(zip(CLASS_NAMES, PALETTE))]


# --------------------------------------------------------------------------------------
# Public functions for the backend
# --------------------------------------------------------------------------------------
def run_pipeline(geojson: dict, year: int, classifier: str = DEFAULT_CLASSIFIER) -> dict:
    """Classify one area for one year.

    The model is trained and tested on LABEL_YEAR (2021), because that is the year our
    WorldCover labels describe, then applied to the requested year.
    """
    validate_year(year)
    validate_classifier(classifier)
    aoi, area_km2 = _prepare_area(geojson)

    model, matrix, train, test, points, n_train_scenes = train_model(aoi, classifier)
    composite, n_scenes = landsat_composite(aoi, year)
    classified = add_indices(composite).classify(model)

    info = ee.Dictionary({"acc": _accuracy_dict(matrix, train, test, points, n_train_scenes),
                          "scenes": n_scenes}).getInfo()
    if info["scenes"] == 0:
        raise ValueError(f"No usable Landsat 8 images for this area in {year}.")

    return {
        "year": year,
        "classifier": classifier,
        "area_km2": round(area_km2, 2),
        "scenes_used": info["scenes"],
        "tile_url": _tile_url(classified, CLASS_VIS),
        "legend": _legend(),
        "accuracy": _format_accuracy(info["acc"]),
    }


def run_change(geojson: dict, year_a: int, year_b: int,
               classifier: str = DEFAULT_CLASSIFIER) -> dict:
    """Classify an area for two years with the same model and measure what changed.

    Each map is smoothed with a 3x3 majority filter first, so single misclassified pixels
    don't show up as false 'change'. Remember that differences between years can also
    come from conditions such as drought, not only real land cover change.
    """
    validate_year(year_a)
    validate_year(year_b)
    if year_a == year_b:
        raise ValueError("Choose two different years.")
    validate_classifier(classifier)
    aoi, area_km2 = _prepare_area(geojson)

    model, matrix, train, test, points, n_train_scenes = train_model(aoi, classifier)

    def classify_year(year):
        composite, n = landsat_composite(aoi, year)
        return add_indices(composite).classify(model).focalMode(1), n

    map_a, n_a = classify_year(year_a)
    map_b, n_b = classify_year(year_b)
    changed = map_a.neq(map_b)
    transition = map_a.multiply(10).add(map_b).updateMask(changed)   # 21 = cropped -> built-up

    pixel_km2 = ee.Image.pixelArea().divide(1e6)

    def grouped_area(class_image):
        return pixel_km2.addBands(class_image).reduceRegion(
            reducer=ee.Reducer.sum().group(groupField=1, groupName="code"),
            geometry=aoi, scale=30, maxPixels=1e10, tileScale=4).get("groups")

    info = ee.Dictionary({
        "acc": _accuracy_dict(matrix, train, test, points, n_train_scenes),
        "scenes_a": n_a, "scenes_b": n_b,
        "transitions": grouped_area(transition),
        "classes_a": grouped_area(map_a),
        "classes_b": grouped_area(map_b),
    }).getInfo()
    for year, n in ((year_a, info["scenes_a"]), (year_b, info["scenes_b"])):
        if n == 0:
            raise ValueError(f"No usable Landsat 8 images for this area in {year}.")

    transitions = sorted(
        ({"from": CLASS_NAMES[int(g["code"]) // 10], "to": CLASS_NAMES[int(g["code"]) % 10],
          "km2": round(g["sum"], 3)} for g in info["transitions"]),
        key=lambda t: t["km2"], reverse=True)

    def class_areas(groups):
        areas = {name: 0.0 for name in CLASS_NAMES}
        areas.update({CLASS_NAMES[int(g["code"])]: round(g["sum"], 3) for g in groups})
        return areas

    return {
        "year_a": year_a,
        "year_b": year_b,
        "classifier": classifier,
        "area_km2": round(area_km2, 2),
        "scenes_used": {str(year_a): info["scenes_a"], str(year_b): info["scenes_b"]},
        "tile_url_a": _tile_url(map_a, CLASS_VIS),
        "tile_url_b": _tile_url(map_b, CLASS_VIS),
        "tile_url_change": _tile_url(changed.selfMask(), CHANGE_VIS),
        "legend": _legend(),
        "class_area_km2": {str(year_a): class_areas(info["classes_a"]),
                           str(year_b): class_areas(info["classes_b"])},
        "changed_km2": round(sum(t["km2"] for t in transitions), 3),
        "transitions": transitions,
        "accuracy": _format_accuracy(info["acc"]),
    }
