"""Build PMTiles with tylertoo and register each collection with portolan."""

from logging import getLogger
from pathlib import Path

import tylertoo
from duckdb import DuckDBPyConnection

from app.config import PARQUET_OPTS, args, catalog_dir, geoms, tmp_dir, world_views

from . import fieldmaps_publish
from ._04d_parquet import catalog_parquet

logger = getLogger(__name__)

# tylertoo reads at most 64 MiB per row, geometry and attributes decoded.
_MAX_ROW_BYTES = 32 << 20


def _tiling_input(conn: DuckDBPyConnection, parquet: Path, split: Path) -> Path:
    """Return parquet, or split with each oversized row split into parts."""
    big = f"octet_length(ST_AsWKB(geometry)) > {_MAX_ROW_BYTES}"
    n = conn.execute(f"SELECT count(*) FROM '{parquet}' WHERE {big}").fetchall()[0][0]
    if not n:
        return parquet
    conn.execute(f"""--sql
        COPY (
            SELECT * FROM '{parquet}' WHERE NOT ({big})
            UNION ALL BY NAME
            SELECT * EXCLUDE (geometry), unnest(ST_Dump(geometry)).geom AS geometry
            FROM '{parquet}' WHERE {big}
        ) TO '{split}' {PARQUET_OPTS}
    """)
    logger.info("%s: %d row(s) split into parts for tiling", parquet, n)
    return split


def main(conn: DuckDBPyConnection, land: str) -> None:
    """Write PMTiles beside each catalog parquet, then `portolan add` its collection."""
    for wld in world_views:
        for geom in geoms:
            parquet = catalog_parquet(land, wld, geom)
            overview = tmp_dir / f"{land}/{wld}/adm0_{geom}_overview.parquet"
            overview.parent.mkdir(parents=True, exist_ok=True)
            split = overview.with_name(f"adm0_{geom}_split.parquet")
            # Every boundary at every zoom: only sub-pixel simplification drops detail.
            tylertoo.overview(
                str(_tiling_input(conn, parquet, split)),
                str(overview),
                max_zoom=12,
                density_drop=False,
                line_thinning=0,
                line_visibility=0,
                polygon_thinning=0,
                polygon_visibility=0,
            )
            tylertoo.export_pmtiles(
                str(overview),
                str(parquet.with_suffix(".pmtiles")),
                layer_name=parquet.stem,
                tile_size_limit=None,
            )
            overview.unlink()
            split.unlink(missing_ok=True)
            wld_date = conn.execute(
                f"SELECT max(wld_date) FROM read_parquet('{parquet}')"
            ).fetchall()[0][0]
            fieldmaps_publish.add(
                catalog_dir,
                str(parquet.parent.relative_to(catalog_dir)),
                "--datetime",
                wld_date.isoformat(),
            )
            logger.info("%s_%s_%s", land, wld, geom)


def finalize() -> None:
    """Validate the whole catalog, then push it to source.coop if --push is set."""
    fieldmaps_publish.run(catalog_dir, "check", "--data-scope", "local")
    logger.info("check")
    if args.push:
        fieldmaps_publish.push(catalog_dir)
