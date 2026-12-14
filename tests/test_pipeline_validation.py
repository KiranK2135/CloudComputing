"""Input-checking tests for the Earth Engine pipeline.

These run without an Earth Engine login, so GitHub Actions can run them on every push:
    pytest tests/
"""
import datetime

import pytest

from earth_engine import pipeline

SQUARE = {"type": "Polygon",
          "coordinates": [[[-7.8, 33.4], [-7.3, 33.4], [-7.3, 33.7], [-7.8, 33.7], [-7.8, 33.4]]]}


def test_accepts_polygon_geometry():
    assert pipeline.validate_geojson(SQUARE) == SQUARE


def test_accepts_feature_from_leaflet_draw():
    feature = {"type": "Feature", "properties": {}, "geometry": SQUARE}
    assert pipeline.validate_geojson(feature) == SQUARE


@pytest.mark.parametrize("bad", [
    None,
    "not geojson",
    {"type": "Point", "coordinates": [-7.5, 33.5]},
    {"type": "Polygon", "coordinates": []},
    {"type": "Feature", "geometry": None},
])
def test_rejects_bad_areas(bad):
    with pytest.raises(ValueError):
        pipeline.validate_geojson(bad)


def test_accepts_valid_years():
    assert pipeline.validate_year(pipeline.MIN_YEAR) == pipeline.MIN_YEAR
    assert pipeline.validate_year(2021) == 2021


@pytest.mark.parametrize("bad", [2012, datetime.date.today().year + 1, "2021", 2021.0, True])
def test_rejects_bad_years(bad):
    with pytest.raises(ValueError):
        pipeline.validate_year(bad)


@pytest.mark.parametrize("name", ["Minimum Distance", "Random Forest"])
def test_paper_classifiers_available(name):
    assert pipeline.validate_classifier(name) == name


def test_rejects_unknown_classifier():
    with pytest.raises(ValueError):
        pipeline.validate_classifier("SVM")


def test_six_classes_with_colours():
    assert len(pipeline.CLASS_NAMES) == len(pipeline.PALETTE) == 6


def test_features_are_bands_plus_paper_indices():
    assert set(pipeline.INDICES) == {"NDVI", "MNDWI", "BSI", "NDBI"}
    assert pipeline.FEATURES == pipeline.SR_BANDS + pipeline.INDICES


def test_clean_replaces_nan_for_json():
    assert pipeline._clean({"a": [float("nan"), 0.5]}) == {"a": [None, 0.5]}


def test_change_rejects_same_year_before_calling_earth_engine():
    with pytest.raises(ValueError):
        pipeline.run_change(SQUARE, 2021, 2021)
