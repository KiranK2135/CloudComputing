# Earth Engine pipeline (UG-21)

Land cover classification and change detection for any area a user draws, based on Ouchra et al. (2023). Owner: **Waleed Khalid**.

The backend only needs to call two functions. All the satellite processing runs on Google Earth Engine's servers under our Cloud project (`in3046-ug-21`). Only small results come back: map tile URLs and numbers.

## Files

| File | What it is |
|---|---|
| `earth_engine/pipeline.py` | The pipeline itself |
| `earth_engine/__init__.py` | Lets the backend write `from earth_engine import run_pipeline` |
| `tests/test_pipeline_validation.py` | Input-check tests. No Earth Engine login needed, so CI can run them |
| `smoke_test.py` | Real end-to-end run on Casablanca. Needs a login; run by hand |
| `requirements-earth-engine.txt` | Packages to add to the backend's requirements |

## How the backend uses it

```python
from earth_engine import init_earth_engine, run_pipeline, run_change

init_earth_engine()          # once, when the FastAPI app starts

result = run_pipeline(area_geojson, 2021, "Random Forest")
change = run_change(area_geojson, 2014, 2023, "Random Forest")
```

Both functions are slow (about 1–3 minutes) because they sample, train and test a model on Earth Engine for that area. That's why the Cloud Storage cache matters.

### Inputs

| Argument | Type | Notes |
|---|---|---|
| `geojson` | dict | A GeoJSON **Polygon or MultiPolygon**, or a **Feature** wrapping one (what Leaflet.draw gives you). Sea is removed automatically. Max **10,000 km² of land** (`MAX_AREA_KM2`). |
| `year`, `year_a`, `year_b` | int | 2014 to the current year (Landsat 8) |
| `classifier` | str | `"Random Forest"` (default), `"Minimum Distance"`, or `"Minimum Distance (Mahalanobis)"` |

Bad input raises **`ValueError`** with a message you can show the user. Return it as an HTTP 400.

### `run_pipeline` returns

```json
{
  "year": 2021,
  "classifier": "Random Forest",
  "area_km2": 1650.4,
  "scenes_used": 38,
  "tile_url": "https://earthengine.googleapis.com/v1/projects/.../tiles/{z}/{x}/{y}",
  "legend": [{"code": 0, "name": "Water", "colour": "#1f4fff"}, "..."],
  "accuracy": {
    "accuracy_year": 2021,
    "overall_accuracy": 0.85,
    "kappa": 0.82,
    "confusion_matrix": [[50, 5, 0, 2, 0, 0], "... 6 rows: actual, 6 columns: predicted"],
    "producers_accuracy": {"Water": 0.88, "...": "..."},
    "users_accuracy": {"Water": 0.93, "...": "..."},
    "points_per_class": {"Water": 150, "...": "..."},
    "train_points": 720, "test_points": 180, "training_scenes": 38
  }
}
```

(The numbers are illustrative.) A class can be `null` in the per-class accuracies if the area has none of it, for example no sand near Casablanca.

### `run_change` returns

The same `classifier`, `area_km2`, `legend` and `accuracy` fields, plus:

```json
{
  "year_a": 2014, "year_b": 2023,
  "scenes_used": {"2014": 35, "2023": 41},
  "tile_url_a": "...", "tile_url_b": "...", "tile_url_change": "...",
  "class_area_km2": {"2014": {"Water": 3.1, "Built-up": 310.5, "...": "..."}, "2023": {"...": "..."}},
  "changed_km2": 230.4,
  "transitions": [{"from": "Cropped", "to": "Built-up", "km2": 98.2}, "... largest first"]
}
```

## Showing the maps in Leaflet

Each `tile_url...` is a standard `{z}/{x}/{y}` tile address:

```js
L.tileLayer(result.tile_url, { attribution: "Google Earth Engine" }).addTo(map);
```

Use `legend` for the colour key. The change layer shows changed pixels in magenta.

**Tile URLs expire after a while.** When caching in Cloud Storage, store the request and the numbers, but don't rely on an old `tile_url` still working days later. Re-run the request, or regenerate the tiles, when they've expired.

## Signing in to Earth Engine

- **On Cloud Run:** `init_earth_engine()` uses the **service account** the Cloud Run service runs as, so no key file is needed. That service account needs these roles on the project:
  - **Earth Engine Resource Viewer** (`roles/earthengine.viewer`)
  - **Service Usage Consumer** (`roles/serviceusage.serviceUsageConsumer`)

  Deploy with `--service-account <name>@in3046-ug-21.iam.gserviceaccount.com`.
- **Locally or in Colab:** run `ee.Authenticate()` once first.
- The project ID can be overridden with the **`EE_PROJECT`** environment variable.

## Design decisions (for the report and video)

- **Landsat 8 Collection 2 Level-2**, because Collection 1, used in the paper, has been retired. Collection 2 needs scale factors (`× 0.0000275 − 0.2`) and QA_PIXEL cloud masking.
- **Labels from ESA WorldCover 2021**, because the paper's hand-placed points can't work for "any area". Only *pure* pixels are used (a 3×3 neighbourhood of one class), which removes mixed edge pixels. WorldCover has no sand class, so bright bare ground (red reflectance > 0.25) becomes sand.
- **Train on 2021, apply to any year**, because 2021 is the year the labels describe. Accuracy is therefore measured on 2021 (`accuracy_year`).
- **Change maps are smoothed** with a 3×3 majority filter before comparison, so single noisy pixels aren't counted as change. Differences between years can also reflect conditions, such as Morocco's 2024 drought, not only real land cover change.
- **Scenes over 40% cloud are skipped** to speed up composites, and **requests are capped at 10,000 km²** to keep Earth Engine responses fast and within quota. That cap is a risk mitigation from our proposal.
