# international

Batch ETL pipeline that generates Administrative Level 0 (country-level) boundary datasets by combining OpenStreetMap land polygons, the U.S. State Department's World Polygons (GSV-derived; pipeline id `usgs`) or the S2Coast-2023 Sentinel-2 coastline (pipeline id `s2coast`) with the State Department's LSIB political boundary lines. Its canonical output is a local Portolan catalog of GeoParquet + PMTiles in `catalog/`; GeoPackage, OpenFileGDB, GeoParquet, and XLSX downloads in `outputs/` are derived from it, for each combination of land source × world view.

## Stack

- **DuckDB** with spatial extension — all spatial processing and all output formats (GPKG, OpenFileGDB, GeoParquet, XLSX) via `COPY TO ... FORMAT GDAL`
- **pandas** — reads attribute CSVs, registered into DuckDB via `conn.register()`
- **httpx2** + **tenacity**: download input data over HTTP/1.1, each fetch retried with exponential backoff
- **tylertoo**, **portolan-cli**: PMTiles and STAC catalog management (portolan needs `tippecanoe` on PATH)
- **Docker**: single-service image (`python:3.14-slim`, dependencies from `uv.lock` via `uv sync --frozen`), no database server

## Pipeline overview

`app/__main__.py` runs `_01_download.main()` once, then iterates `for land in lands` invoking each step's `main(land)` end-to-end before moving on to the next land. Each step × land combination owns its own DuckDB file at `tmp/{land}_{step}.duckdb` (land-first to mirror the loop; created fresh on entry), so `--step` and `--land` are fully isolated and can be re-run independently. After the land loop, `_04_catalog.finalize()` validates the Portolan catalog and `_05_export.finalize()` writes the metadata catalog.

**`_01_download`** (`app/_01_download/`):

1. `_01a_download.main()`: downloads OSM land zip, USGS land zip, S2Coast-2023 shapefile zip (Zenodo record 17092775), LSIB GeoPackage into `tmp/download/`, plus the Scarborough Shoal and Minerva Reefs features (`OSM_REEFS` in `app/config.py`, failing if any is missing) from Overpass into `tmp/download/osm/reefs.json`. Then converts each source to CRS84 GeoParquet with a `geom` column beside its download: `osm/land.parquet`, `usgs/land.parquet` (the un-generalized `DoS_WP_*` layer, dumped to single polygons, Caspian Sea dropped), `s2coast/land.parquet` (`_01b_s2coast.convert`: S2Coast tiles clipped to their 1° cells, with World Polygons in cells without a tile, in the ±180° columns, in cells touching the Caspian and within at least `S2COAST_PATCH_M` of each `OSM coastline` line; vertices within 1e-9° of a 1° line set onto it, pieces snapped to neighbouring seam vertices in two passes and dissolved per 10° block, with `ST_CoverageClean` for blocks left incorrectly noded and for neighbouring blocks whose shared line stays invalid; rebuilt from the live copy when only usgs is fresh), `lsib/lsib.parquet`, and `osm/reefs.parquet` (with `osm_type`, `osm_id`, `name`), so later steps carry no CRS handling. Captures source publication dates atomically with each download (OSM Last-Modified header, LSIB metadata XML, World Polygons release folder name such as `WorldPolygon_11_4_BETA_24Feb2025`, Zenodo record `publication_date`) and writes them to `tmp/download/{osm,usgs,s2coast,lsib}/.date`. Sources are fetched in parallel into `tmp/download/{source}.new/`, then converted one at a time, marked with a `.complete` file and swapped in by rename. On a network error (`httpx2.HTTPError` or `OSError`, such as a host being down) the live copy stays and the run continues on it with a warning naming its date; any other error, or no `.complete` live copy, fails the run.

**`_02_prepare.main(land)`** (`app/_02_prepare/`):

1. `_02a_preprocessing.main(conn, land)`: loads LSIB, splits its South Sudan lines into the Kafia Kingi pieces (at the Sudan claim line in `inputs/adm0_lines.parquet`) and the Ilemi Triangle 1/2/3 pieces (faces of the Administrative and Provisional lines, west to east), relabels the 1949 Armistice Line pieces on and inside the Mount Scopus enclave (the ring around the `ISR_2` point plus the two DMZ lines) as `1949 Armistice Line Mount Scopus`, then reads the requested land source's `land.parquet` (for `osm`, appending the `reefs.parquet` polygons, which OSM maps as reefs and so leaves out of its coastline-derived land, and failing if any intersects that land), snapping land coordinates within 1e-9 of ±180°/±90° to the exact value (fails if any extends past it), and, within `SNAP_WINDOW` (1e-3°) of each `LSIB_SNAP` hint (spots where LSIB vertices sit just off the land source's matching vertex, such as ARG/URY at -58.2438, -34.1748 for `usgs`), snaps LSIB to land vertices within `SNAP_TOL` (1e-9°) with `ST_Snap`; within the same window of each `LAND_SNAP` hint (spots where a land edge passes just off an LSIB vertex, such as VEN/COL at -71.3337, 11.8504 for `s2coast`), snaps land to LSIB vertices within `LAND_SNAP_TOL` (1e-7°), failing if the land there turns invalid
2. `_02b_attributes.main(conn, land)` — loads CSV attribute tables for the requested land

Source publication dates are read from the `.date` files written during download via `app.utils.get_source_date(source)` (no DuckDB table). `wld_date` is the LSIB date; `wld_update` is the land source's date.

**`_03_build.main(land)`** (`app/_03_build/`):

1. `_03a_inputs.main(conn, land)` — copies `lsib_00`/`{land}_*` from `{land}__02_prepare.duckdb`; loads `inputs/adm0_{lines,points}.parquet`; appends LSIB to lines; fails if an input line vertex sits within 1e-6 of ±180°/±90° but not on it (`utils.edge_vertex_issues`, shared with `_04e` and `_05a`)
2. `_03b_polygonize.main(conn, land)` — unions lines → `ST_Polygonize` → joins polygons to points
3. `_03c_continents.main(conn, land)` — dissolves the land polygons crossed by boundary lines into land masses with `ST_CoverageUnion` (World Polygons land is split along borders; each border crossing is then computed once, so neighbouring countries share it exactly) and records the crossed land ids in `{land}_land_01_fids`, failing if the result is invalid; fails if a null-attribute line crosses into one
4. `_03d_intersection.main(conn, land)` — clips voronoi polygons to land (per-row to cap GEOS memory); land not in `{land}_land_01_fids` joins its voronoi polygon whole

**`_04_catalog.main(land)`** (`app/_04_catalog/`):

1. For each `world` in `["intl", "all"]`:
   - `_04a_lines.main`, `_04b_polygons.main`, `_04c_points.main`: final output tables; polygons and points carry `label_cd`/`label_nm` from `label_{world}` in `adm0_points.csv` (blank or 1 Overview, 2 Detail, 3 None; any other value fails `_02b`), and every polygon gets a point; line geometry is each full `lsib_00` line (copied from `_02_prepare`, so LSIB parts in water stay) plus each other `lines_00` row clipped to land, unioned and line-merged per line, with the same attribute join and `rank_{world}` filter; lines with `line_id_{world}` set in `adm0_lines.csv` take that row's attributes and merge into it; lines carry `a_iso3`/`b_iso3`, the `iso3` of the world-view unit on each side (alphabetical; `b_iso3` empty when both sides are one unit), from `_04a_lines.sides`, which splits each `lines_00` row by the `voronoi_00` faces it borders, so a line is unique on (`line_id`, `a_iso3`, `b_iso3`); `a_iso3_{world}`/`b_iso3_{world}` in the CSV override them and merge the overridden pieces into one line; lines output `a_iso3, b_iso3, level` (always 0), `line_id`, then the CSV attributes, without the LSIB `cc1`/`country1`/`cc2`/`country2` join keys
   - `_04d_parquet.main`: writes Hilbert-sorted GeoParquet 2.0 (`geometry` first, no bbox column, `OGC:CRS84`, ZSTD 15) with DuckDB `COPY` to `catalog/{cc0,odbl,ccby}/{humanitarian,disaggregated}/adm0-{polygons,lines,points}/` (land `usgs` → `cc0`, `osm` → `odbl`, `s2coast` → `ccby`; world `intl` → `humanitarian`, `all` → `disaggregated`); polygons get one row per row group (`ROW_GROUP_SIZE_BYTES 1`, since `ROW_GROUP_SIZE` has a floor of about 2,000 rows); voronoi (intl only) goes to `outputs/`
   - `_04e_validate.main`: checks final lines/polygons/points tables (geometry validity, lon/lat bounds, no vertex within 1e-6 of ±180°/±90° but off it, no overlapping parts within a line, ID uniqueness, attribute-join completeness, polygon topology, points-to-polygons row parity) before world-scoped tables are dropped; `ST_CoverageInvalidEdges` at gap width `XY_TOLERANCE` (1e-8°, Esri's default lat/lon XY tolerance) is the coverage check; a width of 1e-5° also flags open-sea notches where a border splits a sharp coastline angle, which are expected
   - `_04f_cleanup.main`: drops per-world tables to free memory before the next world iteration
2. `_04g_portolan.main`: builds a PMTiles file beside each catalog parquet with tylertoo (rows whose geometry WKB is over 32 MiB are split into parts in a temporary copy, since tylertoo rejects decoded rows over 64 MiB), then `portolan add <collection>`, which registers the PMTiles, default style, and thumbnail

**`_04_catalog.finalize()`** runs `portolan check --data-scope local` once after all lands, then `fieldmaps_publish.push` when `--push` is set.

**`_05_export.main(land)`** (`app/_05_export/`): `_05a_outputs.main` copies each catalog parquet to `outputs/adm0/{land}/{world}/` and derives GPKG + GDB (EPSG:4326) + XLSX from it, verifying row counts and, for the parquet, GPKG and GDB, that no vertex sits within 1e-6 of ±180°/±90° but off it. **`_05_export.finalize()`** calls `_05b_meta.main()` to write the metadata JSON/CSV/XLSX catalog.

## Key patterns

### DuckDB connection

```python
from .utils import get_conn
conn = get_conn("_02_prepare", land)  # creates tmp/{land}__02_prepare.duckdb, deletes if exists
```

### Table naming

All intermediate tables are prefixed by `land` and optionally `world`:

- `osm_land_00`, `usgs_lines_01`, `osm_polygons_01_a_intl`

Use double-quoted f-strings everywhere: `f'DROP TABLE IF EXISTS "{table}"'`

### Importing spatial files

```python
conn.execute(f'CREATE TABLE "{table}" AS SELECT * FROM ST_Read(\'{path}\')')
```

### Registering DataFrames

```python
conn.register("df_temp", df)
conn.execute(f'CREATE OR REPLACE TABLE "{table}" AS SELECT * FROM df_temp')
conn.unregister("df_temp")
```

### DuckDB spatial function differences

`ST_Union(geom)` aggregate → `ST_Union_Agg(geom)`

`ST_Polygonize(geom)` → `ST_Polygonize(list(geom))` (takes `GEOMETRY[]`)

`ST_Dump` returns `STRUCT(geom GEOMETRY, path INTEGER[])[]` — access via `UNNEST(...).geom`:

```sql
SELECT UNNEST(ST_Dump(ST_Polygonize(list(geom)))).geom AS geom FROM ...
```

### Exporting

All exports go through DuckDB `COPY TO`. The spatial extension bundles GDAL, so no system GDAL is required.

**GeoPackage** — driver name is `GPKG`, not `GeoPackage`:

```sql
COPY (SELECT * EXCLUDE id FROM "table" ORDER BY adm0_id)
TO 'file.gpkg' (FORMAT GDAL, DRIVER 'GPKG')
```

**OpenFileGDB** — wrap geom in `ST_MakeValid` and pin `GEOMETRY_TYPE` (driver requires a single geometry type per layer):

```sql
COPY (
    SELECT * EXCLUDE (id, geom), ST_MakeValid(geom) AS geom
    FROM "table" ORDER BY adm0_id
)
TO 'file.gdb' (FORMAT GDAL, DRIVER 'OpenFileGDB', GEOMETRY_TYPE 'MULTIPOLYGON')
```

**GeoParquet**:

```sql
COPY (
    SELECT ST_SetCRS(geom, 'OGC:CRS84') AS geometry, * EXCLUDE (id, geom)
    FROM "table"
    ORDER BY ST_Hilbert(geom, ST_Extent(ST_MakeEnvelope(-180, -90, 180, 90)))
)
TO 'file.parquet' (
    COMPRESSION ZSTD, COMPRESSION_LEVEL 15, GEOPARQUET_VERSION V2,
    ROW_GROUP_SIZE_BYTES 1  -- polygons only
)
```

**XLSX** — attributes only (drop geom):

```sql
COPY (SELECT * EXCLUDE (id, geom) FROM "table" ORDER BY adm0_id)
TO 'file.xlsx' (FORMAT GDAL, DRIVER 'XLSX')
```

## Input sources

| Constant           | Source                                                     |
| ------------------ | ---------------------------------------------------------- |
| `LAND_OSM_URL`     | osmdata.openstreetmap.de — land-polygons-complete-4326.zip |
| `LAND_USGS_URL`    | data.geodata.state.gov — World Polygons (GSV-derived)      |
| `LAND_S2COAST_URL` | zenodo.org: S2Coast-2023 shapefiles (CC-BY-4.0)            |
| `LSIB_URL`         | data.geodata.state.gov — LSIB GeoPackage                   |
| `OVERPASS_URL`     | overpass-api.de: Scarborough Shoal and Minerva Reefs       |

## Output structure

```
catalog/
  catalog.json, README.md, AGENTS.md, .portolan/{config,metadata}.yaml
  _assets/logo-512.png   (catalog logo, rel="icon" link in catalog.json)

catalog/{cc0,odbl,ccby}/{humanitarian,disaggregated}/adm0-{polygons,lines,points}/
  adm0_*.parquet, adm0_*.pmtiles, adm0_*.thumb.jpg, collection.json, versions.json   (gitignored)
  README.md, AGENTS.md, styles/default.json, .portolan/metadata.yaml

outputs/adm0/{osm,usgs,s2coast}/{intl,all}/
  adm0_polygons.{gpkg,gdb,parquet,xlsx}.zip / .parquet / .xlsx
  adm0_lines.{gpkg,gdb,parquet,xlsx}
  adm0_points.{gpkg,gdb,parquet,xlsx}
  adm0_voronoi.gpkg.zip      (intl only)
```

Change the catalog logo with `portolan logo <file> --title "FieldMaps logo"` run in `catalog/`; it replaces both the image and the link.

## Running

```bash
docker compose build
docker compose run app
```

Local dev (DuckDB spatial extension auto-installs on first run):

```bash
uv run python -m app                                    # all steps
uv run python -m app --step _01_download                # fetch sources only
uv run python -m app --step _02_prepare                 # single step
uv run python -m app --step _03_build --debug           # profile + preserve intermediates + dump to tmp/debug/
uv run python -m app --step _03_build --land usgs       # iterate on one land source
STEP=_03_build DEBUG=1 LAND=usgs uv run python -m app   # also via env vars
```

Flags:
- `--debug` / `DEBUG=1` — wraps DuckDB connection (logs wall-clock, peak RSS, duckdb-memory delta per query, coalescing consecutive same-label executes into `query xN ...` summaries); `discard()` becomes a no-op (intermediate tables persist); after each `step.main(land)`, tables are dumped under `tmp/debug/`. Layout mirrors the land-outer loop, with only the land and step as folders: per-land tables go to `tmp/debug/{land}/{step}/{table}.parquet` (with the `{land}_` prefix stripped from the filename); shared tables go to `tmp/debug/{step}/{table}.parquet`. Examples: `osm_attributes_lines` → `tmp/debug/osm/_02_prepare/attributes_lines.parquet`; `osm_polygons_01_a_intl` → `tmp/debug/osm/_04_catalog/polygons_01_a_intl.parquet`; `lsib_00` → `tmp/debug/_02_prepare/lsib_00.parquet`; `dates` → `tmp/debug/_02_prepare/dates.parquet`. Implied by `--step` and `--land` (any partial run is treated as iteration).
- `--step {_01_download,_02_prepare,_03_build,_04_catalog,_05_export}` / `STEP=...` — run only the named step; default runs all five. Implies `--debug`.
- `--land {osm,usgs,s2coast}` / `LAND=...` — process only one land source (default: all). Use for fast iteration; verify with all before merging. Implies `--debug`.
- `--push` / `PUSH=1`: push the catalog to Source Cooperative after `_04_catalog.finalize()` validates it (see Publishing).

### Sub-step iteration with `iter.py`

To iterate on one sub-step (e.g. `app/_03_build/_03d_intersection.py`) without re-running the prior sub-steps each cycle:

```bash
# one-time, after a successful --debug run (intermediate tables preserved):
cp tmp/usgs__03_build.duckdb tmp/usgs__03_build.snap.duckdb

# per iteration: restores the snapshot then calls the named sub-step's main(conn, land) directly
uv run iter.py _03_build _03d_intersection usgs
DEBUG=1 uv run iter.py _03_build _03d_intersection usgs   # with profile output
```

Re-snapshot after intentional pipeline changes (`uv run python -m app --step _03_build --land usgs --debug` then re-`cp`).

## Publishing

The catalog publishes to Source Cooperative at `s3://fieldmaps/international/` as a FieldMaps service account. Save its `sck_` API key to a file only your user can read, then set `AWS_ROLE_ARN` (`arn:aws:iam::<service-account-id>:role/FullAccess`) and `AWS_WEB_IDENTITY_TOKEN_FILE` (absolute path to the key file) in the repo-root `.env`, from `.env.example`, with no `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` or `AWS_SESSION_TOKEN` in `.env` or the shell, since the AWS CLI uses those first. Needs AWS CLI 2.13 or later.

Check access:

```bash
env -i HOME=$HOME PATH=$PATH bash -c 'set -a; source .env; set +a; aws s3 ls s3://fieldmaps/international/'
```

Push with `--push` / `PUSH=1`: after `portolan check`, `_04_catalog.finalize()` runs `aws s3 sync` of `catalog/` to `PORTOLAN_REMOTE` with `AWS_CONFIG_FILE=aws.config` (per-part retries, classic transfer client), first everything except `versions.json`, then the `versions.json` files, skipping hidden paths. A failed upload makes `aws s3 sync` exit non-zero and the push raises. Needs the AWS CLI on PATH. To push an already-built catalog without rerunning `_04_catalog`:

```bash
uv run python -c 'from app.config import catalog_dir; from app._04_catalog import fieldmaps_publish as p; p.push(catalog_dir)'
```

`app/_04_catalog/fieldmaps_publish.py` is kept byte-identical with `fieldmaps/subnational`; change it in both repos.

## Coding preferences

- **Decision records**: `docs/adr/` holds the topology decisions (no precision reduction, coverage dissolve, LSIB snap hints, S2Coast fill, land snap hints) with their measurements
- **Verify options against docs** — before writing any non-obvious option name (DuckDB COPY TO drivers, GDAL driver options exposed via DuckDB, etc.), check official docs (duckdb.org, gdal.org); never infer from analogous APIs
- **DuckDB spatial OOM** — avoid vectorized spatial joins on large GEOS geometries; use per-row Python loops passing geometry as a WKB parameter (`ST_GeomFromWKB($1)`) so DuckDB creates one GEOS object per `execute()` call instead of N per chunk; see memory for full patterns and benchmarks
- **Scalar subquery vs WKB param** — `WHERE ST_Crosses(a.geom, (SELECT geom FROM t))` OOMs but `WHERE ST_Crosses(a.geom, ST_GeomFromWKB($1))` with the WKB fetched once in Python does not: DuckDB re-evaluates a scalar subquery per vectorized chunk, creating an extra GEOS object each time; a bound param is materialized once for the whole query
