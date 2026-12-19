"""Pipeline-wide constants and configuration."""

import os
from argparse import ArgumentParser
from logging import INFO, basicConfig
from os import getenv
from pathlib import Path

basicConfig(
    level=INFO,
    format="%(asctime)s - %(name)s - %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

_BOOL_VALS = ("YES", "ON", "TRUE", "1")


def _bool_flag(env_var: str) -> dict:
    return {
        "default": getenv(env_var) in _BOOL_VALS,
        "type": lambda v: v is None or v.upper() in _BOOL_VALS,
        "nargs": "?",
        "const": True,
    }


ALL_LANDS = ("osm", "usgs", "s2coast")

parser = ArgumentParser(description="Generate ADM0 boundary datasets.")
parser.add_argument("--debug", **_bool_flag("DEBUG"))
parser.add_argument(
    "--step",
    default=getenv("STEP"),
    choices=["_01_download", "_02_prepare", "_03_build", "_04_catalog", "_05_export"],
)
parser.add_argument(
    "--land",
    default=getenv("LAND"),
    choices=ALL_LANDS,
    help="Process only one land source (default: all). Speeds up iteration.",
)
parser.add_argument("--push", **_bool_flag("PUSH"))
args = parser.parse_args()

step = args.step
debug = args.debug or step is not None or args.land is not None

# --- XML namespaces for LSIB metadata parsing ---
LSIB_NS = {
    "gco": "http://www.isotc211.org/2005/gco",
    "gmd": "http://www.isotc211.org/2005/gmd",
}

# --- Download URLs ---
DATA_URL = "https://data.fieldmaps.io/adm0"
LAND_OSM_URL = (
    "https://osmdata.openstreetmap.de/download/land-polygons-complete-4326.zip"
)
LAND_USGS_URL = "https://data.geodata.state.gov/WorldPolygons.zip"
LAND_S2COAST_URL = "https://zenodo.org/api/records/17092775/files/S2Coast2023_ERSIShapeFile_vector.zip/content"
S2COAST_RECORD_URL = "https://zenodo.org/api/records/17092775"
# Width of the strip along S2Coast's OSM-sourced coastline filled from World Polygons.
S2COAST_PATCH_M = 300
LSIB_URL = "https://data.geodata.state.gov/LSIB.gpkg"
LSIB_META_URL = "https://geodata.state.gov/geonetwork/srv/api/records/3bdb81a0-c1b9-439a-a0b1-85dac30c59b2"
OVERPASS_URL = "https://overpass-api.de/api/interpreter"
# Scarborough Shoal and Minerva Reefs: mapped as reefs, so absent from OSM land.
OSM_REEFS = {"way": (43145194, 43145209), "relation": (18554868,)}
# Spots where LSIB vertices sit just off the land source's matching vertex.
LSIB_SNAP = {"usgs": [(-58.2438, -34.1748)]}
# Spots where a land edge passes just off an LSIB vertex, leaving a sub-mm sea gap.
LAND_SNAP = {"s2coast": [(-71.3337, 11.8504)]}
SNAP_WINDOW = 1e-3
SNAP_TOL = 1e-9
LAND_SNAP_TOL = 1e-7

# --- Export options ---
PARQUET_OPTS = "(COMPRESSION ZSTD, COMPRESSION_LEVEL 15, GEOPARQUET_VERSION V2)"
# Esri default lat/lon XY tolerance (1 mm), in degrees.
XY_TOLERANCE = 1e-8
os.environ["OGR_ORGANIZE_POLYGONS"] = "ONLY_CCW"

# label_{world} codes in adm0_points.csv, blank meaning 1.
LABEL_NAMES = {1: "Overview", 2: "Detail", 3: "None"}

# --- Pipeline dimensions ---
lands = [args.land] if args.land else list(ALL_LANDS)
world_views = ["intl", "all"]

geoms = ["polygons", "lines", "points"]

# --- Output layer definitions: (geom_name, geom_type, table_suffix) ---
EXPORT_LAYERS = [
    ("lines", "MultiLineString", "lines_02"),
    ("points", "Point", "points_01"),
    ("polygons", "MultiPolygon", "polygons_01_a"),
    ("voronoi", "MultiPolygon", "voronoi_01_a"),
]

# --- Intermediate table suffixes dropped after each world-view ---
LAYERS_WORLD = [
    "lines_02",
    "points_01",
    "polygons_01_a",
    "polygons_01_p",
    "voronoi_01_a",
]

# --- Catalog folder per (land, world view) ---
CATALOG_DIR = {
    ("usgs", "intl"): "cc0/humanitarian",
    ("usgs", "all"): "cc0/disaggregated",
    ("osm", "intl"): "odbl/humanitarian",
    ("osm", "all"): "odbl/disaggregated",
    ("s2coast", "intl"): "ccby/humanitarian",
    ("s2coast", "all"): "ccby/disaggregated",
}

# --- Directories ---
cwd = Path(__file__).parent
tmp_dir = cwd / "../tmp"
download_dir = tmp_dir / "download"
input_dir = cwd / "../inputs"
output_dir = cwd / "../outputs"
catalog_dir = cwd / "../catalog"
