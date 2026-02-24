"""
Flask API for the Coffee Plantation Mapper (Ermera, Timor-Leste).

This module exposes the GEE analysis pipeline – Sentinel-2 compositing,
NDVI/NDWI/NDMI masking, slope/elevation/temperature filtering, and a 500-tree
Random Forest classifier – as lightweight REST endpoints so that a standard
Leaflet.js frontend can consume the results without running inside the GEE
Code Editor.

Architecture overview
---------------------
  Browser (Leaflet.js)
        │  GET /api/map-layers?start=…&end=…
        ▼
  Flask (this file)
        │  ee.Image.getMapId(vis_params) → XYZ tile URL
        ▼
  Google Earth Engine cloud
        │  Sentinel-2 imagery, MODIS LST, SRTM DEM, ALOS DSM
        ▼
  Tile served directly from EE to the browser

Endpoints
---------
GET /                   Serve the Leaflet frontend.
GET /api/map-layers     Return GEE tile URLs for all display layers.
GET /api/area-stats     Return yearly area statistics (pre-computed).
GET /api/classify       Re-run the RF classifier for a custom date range.
"""

import json
import os

import ee
from flask import Flask, jsonify, render_template, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

# ---------------------------------------------------------------------------
# Earth Engine initialisation
# ---------------------------------------------------------------------------

def _init_ee():
    """
    Initialise the EE Python client.

    Locally: set GOOGLE_APPLICATION_CREDENTIALS to a service-account JSON key,
    or run `earthengine authenticate` once to create the default credentials.
    In production: inject the service-account key via an environment variable.
    """
    credentials_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if credentials_path:
        credentials = ee.ServiceAccountCredentials(
            email=None, key_file=credentials_path
        )
        ee.Initialize(credentials)
    else:
        ee.Initialize()


_init_ee()

# ---------------------------------------------------------------------------
# Shared constants – mirror the GEE JavaScript constants exactly
# ---------------------------------------------------------------------------

ERMERA = ee.FeatureCollection("users/chaillleexy/Ermera")
BANDS = ["B2", "B3", "B4", "B5", "B6", "B7", "B8", "B8A", "B11", "B12"]

# RF training-point counts – match the GEE JS script values
COFFEE_TRAINING_POINTS = 5000
FOREST_TRAINING_POINTS = 3000
URBAN_TRAINING_POINTS  = 1000

# Path to the pre-computed area statistics JSON file
_AREA_STATS_FILE = os.path.join(os.path.dirname(__file__), "data", "area_stats.json")

# Static terrain masks (computed once; never change between requests)
_SLOPE = ee.Terrain.slope(ee.Image("USGS/SRTMGL1_003")).rename("slope")
_SLOPE_MASK = _SLOPE.gte(5).And(_SLOPE.lt(20))
_ELEVATION = ee.Image("JAXA/ALOS/AW3D30/V2_2").select("AVE_DSM")
_ELEVATION_MASK = _ELEVATION.gte(700).And(_ELEVATION.lte(1900))

# ---------------------------------------------------------------------------
# Analysis helpers – Python equivalents of the GEE JS functions
# ---------------------------------------------------------------------------


def _sentinel_composite(start: str, end: str) -> ee.Image:
    """Low-cloud Sentinel-2 SR mean composite for the given period."""
    return (
        ee.ImageCollection("COPERNICUS/S2_SR")
        .filterDate(start, end)
        .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 1))
        .mean()
        .select(BANDS)
    )


def _basic_mask(sentinel: ee.Image) -> ee.Image:
    """NDVI >= 0.2 AND NDWI < 0.3 — vegetated, non-water pixels."""
    ndvi = sentinel.normalizedDifference(["B8", "B4"])
    ndwi = sentinel.normalizedDifference(["B3", "B8"])
    return ndvi.gte(0.2).And(ndwi.lt(0.3))


def _suitable_mask(sentinel: ee.Image, start: str, end: str) -> ee.Image:
    """
    Full suitability mask combining spectral, topographic, and thermal criteria.

    Criteria (matching the JS script)
    ----------------------------------
    NDVI  >= 0.2   (vegetation cover)
    NDWI  <  0.3   (exclude water bodies)
    NDMI  >= 0.2   (sufficient canopy moisture)
    Slope  5–20°   (suitable gradient)
    Elevation 700–1900 m  (Arabica coffee altitude range)
    LST   15–24 °C  (optimal temperature range from MODIS)
    """
    basic = _basic_mask(sentinel)
    ndmi = sentinel.normalizedDifference(["B8", "B11"])

    temp_mask = (
        ee.ImageCollection("MODIS/006/MOD11A2")
        .filterDate(start, end)
        .select("LST_Day_1km")
        .map(lambda img: img.multiply(0.02).subtract(273.15))
        .map(lambda img: img.gte(15).And(img.lte(24)))
        .mean()
    )

    return (
        basic
        .And(ndmi.gte(0.2))
        .And(_SLOPE_MASK)
        .And(temp_mask)
        .And(_ELEVATION_MASK)
    )


def _train_and_classify(
    basic_image: ee.Image,
    suitable_image: ee.Image,
) -> dict:
    """
    Train a 500-tree Random Forest classifier and return per-class prediction
    images, mirroring `model_training()` in CoffeeArea_Freeload_script.js.

    Classes:  0 = coffee plantation,  1 = forest,  2 = urban / built-up.
    """
    coffee_pts = suitable_image.sample(
        region=ERMERA.geometry(), scale=10, numPixels=COFFEE_TRAINING_POINTS, geometries=True
    ).map(lambda f: f.set("class", 0))

    forest_pts = ee.FeatureCollection.randomPoints(
        region=ERMERA.geometry(), points=FOREST_TRAINING_POINTS
    ).map(lambda f: f.set("class", 1))

    urban_pts = ee.FeatureCollection.randomPoints(
        region=ERMERA.geometry(), points=URBAN_TRAINING_POINTS
    ).map(lambda f: f.set("class", 2))

    all_pts = (
        ee.FeatureCollection([coffee_pts, forest_pts, urban_pts])
        .flatten()
        .randomColumn()
    )

    training_fc = basic_image.sampleRegions(
        collection=all_pts.filter(ee.Filter.lt("random", 0.7)),
        properties=["class"],
        scale=10,
    )
    validation_fc = basic_image.sampleRegions(
        collection=all_pts.filter(ee.Filter.gte("random", 0.7)),
        properties=["class"],
        scale=10,
    )

    model = ee.Classifier.smileRandomForest(500).train(training_fc, "class")
    prediction = basic_image.classify(model)

    return {
        "coffee":     prediction.updateMask(prediction.eq(0)).clip(ERMERA),
        "forest":     prediction.updateMask(prediction.eq(1)).clip(ERMERA),
        "urban":      prediction.updateMask(prediction.eq(2)).clip(ERMERA),
        "model":      model,
        "validation": validation_fc,
    }


def _tile_url(image: ee.Image, vis_params: dict) -> str:
    """
    Return a Leaflet-compatible XYZ tile URL template for an EE image.

    The EE Python client's `getMapId()` returns a TileFetcher whose
    `url_format` is already in {z}/{x}/{y} form, ready for L.tileLayer().
    """
    return image.getMapId(vis_params)["tile_fetcher"].url_format


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.route("/")
def index():
    """Serve the Leaflet.js frontend."""
    return render_template("index.html")


@app.route("/api/map-layers")
def map_layers():
    """
    Run the full analysis pipeline for a given year and return tile URLs.

    Query parameters
    ----------------
    start : ISO date string (default: 2022-01-01)
    end   : ISO date string (default: 2022-12-31)

    Response JSON
    -------------
    {
      "rgb":      "<tile_url>",   // Sentinel-2 true-colour composite
      "suitable": "<tile_url>",   // green suitability mask
      "coffee":   "<tile_url>",   // cyan RF coffee classification
      "forest":   "<tile_url>",   // pink RF forest classification
      "urban":    "<tile_url>"    // purple RF urban classification
    }
    """
    start = request.args.get("start", "2022-01-01")
    end   = request.args.get("end",   "2022-12-31")

    sentinel      = _sentinel_composite(start, end)
    basic         = _basic_mask(sentinel)
    basic_image   = sentinel.updateMask(basic)
    suitable      = _suitable_mask(sentinel, start, end)
    suitable_image = sentinel.updateMask(suitable)

    classified = _train_and_classify(basic_image, suitable_image)

    return jsonify({
        "rgb":      _tile_url(basic_image.clip(ERMERA),
                              {"min": 0, "max": 3000, "bands": ["B4", "B3", "B2"]}),
        "suitable": _tile_url(suitable.selfMask().clip(ERMERA),
                              {"palette": ["49cc47"], "opacity": 0.7}),
        "coffee":   _tile_url(classified["coffee"],
                              {"palette": ["2ff5ff"], "opacity": 0.7}),
        "forest":   _tile_url(classified["forest"],
                              {"palette": ["ff69b4"], "opacity": 0.7}),
        "urban":    _tile_url(classified["urban"],
                              {"palette": ["800080"], "opacity": 0.7}),
    })


@app.route("/api/area-stats")
def area_stats():
    """
    Return yearly area statistics (hectares) for suitable and existing coffee
    regions, 2018–2023.

    Data is loaded from data/area_stats.json, which matches the `ecoregions`
    FeatureCollection hard-coded in the GEE UI panel.
    """
    with open(_AREA_STATS_FILE, encoding="utf-8") as f:
        stats = json.load(f)
    return jsonify(stats)


@app.route("/api/classify")
def classify():
    """
    Re-run the RF classifier for an arbitrary date range.

    Query parameters
    ----------------
    start : ISO date string
    end   : ISO date string

    Response JSON
    -------------
    {
      "coffee_tile":       "<tile_url>",
      "overall_accuracy":  0.87,
      "period":            {"start": "…", "end": "…"}
    }
    """
    start = request.args.get("start", "2022-01-01")
    end   = request.args.get("end",   "2022-12-31")

    sentinel       = _sentinel_composite(start, end)
    basic_image    = sentinel.updateMask(_basic_mask(sentinel))
    suitable_image = sentinel.updateMask(_suitable_mask(sentinel, start, end))

    classified = _train_and_classify(basic_image, suitable_image)

    validated  = classified["validation"].classify(classified["model"])
    accuracy   = (
        validated
        .errorMatrix("class", "classification")
        .accuracy()
        .getInfo()
    )

    return jsonify({
        "coffee_tile":      _tile_url(classified["coffee"],
                                      {"palette": ["2ff5ff"], "opacity": 0.7}),
        "overall_accuracy": round(accuracy, 4),
        "period":           {"start": start, "end": end},
    })


if __name__ == "__main__":
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(debug=debug, port=5000)
