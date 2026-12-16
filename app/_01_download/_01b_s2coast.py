"""Build S2Coast land, with World Polygons where S2Coast has no tile or uses OSM."""

from logging import getLogger
from pathlib import Path
from shutil import rmtree

import numpy as np
import pyarrow as pa
import shapely
from duckdb import DuckDBPyConnection, InvalidInputException, connect

from app.config import PARQUET_OPTS, S2COAST_PATCH_M, XY_TOLERANCE
from app.utils import raise_issues

logger = getLogger(__name__)
BLOCK = 10
TOL = 1e-9
# Polygons with more vertices are clipped one per execute to bound GEOS memory.
BIG = 20_000
CELL = r"""
    CASE WHEN regexp_extract(Location, '^\d+([EW])', 1) = 'W' THEN -1 ELSE 1 END
        * regexp_extract(Location, '^(\d+)', 1)::INT AS cx,
    CASE WHEN regexp_extract(Location, '([NS])$', 1) = 'S' THEN -1 ELSE 1 END
        * regexp_extract(Location, '(\d+)[NS]$', 1)::INT AS cy
"""


def _conn(db: Path | None = None) -> DuckDBPyConnection:
    conn = connect(str(db) if db else ":memory:")
    conn.execute("LOAD spatial")
    conn.execute("SET geometry_always_xy = true")
    conn.execute("SET threads = 5")
    return conn


def _prep(d: Path, usgs: Path, db: Path) -> None:
    """Load tiles, OSM coastline, World Polygons and Caspian cells into one file."""
    from ._01a_download import _wp_layer  # noqa: PLC0415 (_01a imports this module)

    gpkg = next(usgs.rglob("WorldPolygons*.gpkg"))
    tiles = next(d.rglob("S2Coast-2023_Polygon_fishnet.shp"))
    lines = next(d.rglob("S2Coast-2023_Polyline_diss.shp"))
    with _conn(db) as conn:
        conn.execute(f"""--sql
            CREATE TABLE tiles AS
            SELECT {CELL}, ST_MakeValid(ST_SetCRS(geom, 'OGC:CRS84')) AS geom
            FROM ST_Read('{tiles}')
        """)
        conn.execute(f"""--sql
            CREATE TABLE osm AS
            SELECT {CELL}, ST_SetCRS(geom, 'OGC:CRS84') AS geom
            FROM ST_Read('{lines}') WHERE Source = 'OSM coastline'
        """)
        conn.execute(f"""--sql
            CREATE TABLE u AS
            SELECT FID, geom, ST_XMin(geom) AS x0, ST_YMin(geom) AS y0,
                ST_XMax(geom) AS x1, ST_YMax(geom) AS y1
            FROM read_parquet('{usgs / "land.parquet"}')
        """)
        # Caspian Sea is the only DoS_WP_* feature without a WP_Name.
        conn.execute(f"""--sql
            CREATE TABLE caspian AS
            SELECT x AS cx, y AS cy
            FROM range(-180, 180) AS a(x), range(-90, 90) AS b(y),
                ST_Read('{gpkg}', layer='{_wp_layer(gpkg)}') AS w
            WHERE w.WP_Name IS NULL
                AND ST_Intersects(ST_MakeEnvelope(x, y, x + 1, y + 1), w.geom)
        """)


def _pieces(db: Path, work: Path, bx: int, by: int) -> None:
    """Write one block's S2Coast and World Polygons pieces and its patch zone edges."""
    block_id = (bx + 180) // BLOCK * 100 + (by + 90) // BLOCK
    in_block = f"cx >= {bx} AND cx < {bx + BLOCK} AND cy >= {by} AND cy < {by + BLOCK}"
    with _conn() as conn:
        conn.execute(f"ATTACH '{db}' AS s (READ_ONLY)")
        conn.execute(f"CREATE TABLE tiles AS SELECT * FROM s.tiles WHERE {in_block}")
        conn.execute("CREATE TABLE zone (cx INT, cy INT, geom GEOMETRY('OGC:CRS84'))")
        cells = f"SELECT DISTINCT cx, cy FROM s.osm WHERE {in_block}"
        # One cell per execute: fjord cells hold up to 0.8M line vertices.
        for cx, cy in conn.execute(cells).fetchall():
            conn.execute(f"""--sql
                INSERT INTO zone
                SELECT {cx}, {cy}, ST_Intersection(
                    ST_Buffer(
                        ST_Union_Agg(geom),
                        {S2COAST_PATCH_M} / (111320 * cos(radians({cy} + 0.5)))
                    ),
                    ST_MakeEnvelope({cx}, {cy}, {cx} + 1, {cy} + 1)
                )
                FROM s.osm WHERE cx = {cx} AND cy = {cy}
            """)
        # S2Coast stops short of ±180 and maps the Caspian as land, so those cells
        # come from World Polygons, which drops the Caspian.
        conn.execute("""--sql
            CREATE TABLE s2c AS
            SELECT cx, cy FROM tiles WHERE cx NOT IN (179, -180)
                AND (cx, cy) NOT IN (SELECT (cx, cy) FROM s.caspian)
        """)
        conn.execute("CREATE TABLE p (src VARCHAR, geom GEOMETRY('OGC:CRS84'))")
        conn.execute("""--sql
            INSERT INTO p
            SELECT 's2coast', UNNEST(ST_Dump(ST_Intersection(
                coalesce(ST_Difference(t.geom, z.geom), t.geom),
                ST_MakeEnvelope(t.cx, t.cy, t.cx + 1, t.cy + 1)
            ))).geom
            FROM tiles AS t LEFT JOIN zone AS z USING (cx, cy)
            WHERE (t.cx, t.cy) IN (SELECT (cx, cy) FROM s2c)
        """)
        fill = conn.execute(f"""--sql
            SELECT ST_AsWKB(ST_Union_Agg(g)) FROM (
                SELECT ST_MakeEnvelope(x, y, x + 1, y + 1) AS g
                FROM range({bx}, {bx + BLOCK}) AS a(x),
                    range({by}, {by + BLOCK}) AS b(y)
                WHERE (x, y) NOT IN (SELECT (cx, cy) FROM s2c)
                UNION ALL SELECT geom FROM zone
            )
        """).fetchall()[0][0]
        if fill is not None:
            f = "ST_SetCRS(ST_GeomFromWKB($1), 'OGC:CRS84')"
            conn.execute(
                f"""--sql
                CREATE TABLE ui AS SELECT FID, ST_NPoints(geom) AS n FROM s.u
                WHERE x1 >= {bx} AND x0 <= {bx + BLOCK}
                    AND y1 >= {by} AND y0 <= {by + BLOCK}
                    AND ST_Intersects(geom, {f})
                """,
                [fill],
            )
            # Small polygons are clipped per fill cell so each GEOS call stays small.
            conn.execute(f"""--sql
                CREATE TABLE fc AS
                SELECT x AS cx, y AS cy, ST_MakeEnvelope(x, y, x + 1, y + 1) AS geom
                FROM range({bx}, {bx + BLOCK}) AS a(x),
                    range({by}, {by + BLOCK}) AS b(y)
                WHERE (x, y) NOT IN (SELECT (cx, cy) FROM s2c)
                UNION ALL
                SELECT cx, cy, geom FROM zone
                WHERE (cx, cy) IN (SELECT (cx, cy) FROM s2c)
            """)
            conn.execute(f"""--sql
                INSERT INTO p
                SELECT 'usgs', UNNEST(ST_Dump(ST_Intersection(u.geom, fc.geom))).geom
                FROM (
                    SELECT geom, x0, y0, x1, y1 FROM s.u
                    WHERE FID IN (SELECT FID FROM ui WHERE n < {BIG})
                ) AS u
                JOIN fc ON u.x1 >= fc.cx AND u.x0 <= fc.cx + 1
                    AND u.y1 >= fc.cy AND u.y0 <= fc.cy + 1
            """)
            big = conn.execute(f"SELECT FID FROM ui WHERE n >= {BIG}").fetchall()
            for (fid,) in big:
                conn.execute(
                    f"""--sql
                    INSERT INTO p
                    SELECT 'usgs', UNNEST(ST_Dump(ST_Intersection(geom, {f}))).geom
                    FROM s.u WHERE FID = $2
                    """,
                    [fill, fid],
                )
        conn.execute("DELETE FROM p WHERE ST_IsEmpty(geom) OR ST_Dimension(geom) < 2")
        # An empty parquet loses its GEOMETRY type, so empty outputs are not written.
        if not conn.execute("SELECT count(*) FROM p").fetchall()[0][0]:
            return
        conn.execute(f"""--sql
            COPY (
                SELECT {block_id}::BIGINT * 10000000 + row_number() OVER () AS id,
                    src, geom
                FROM p
            ) TO '{work / "pieces" / f"{bx}_{by}.parquet"}' {PARQUET_OPTS}
        """)
        if conn.execute("SELECT count(*) FROM zone").fetchall()[0][0]:
            conn.execute(f"""--sql
                COPY (SELECT ST_Boundary(geom) AS geom FROM zone)
                TO '{work / "zones" / f"{bx}_{by}.parquet"}' {PARQUET_OPTS}
            """)


def _canon(work: Path, bx: int, by: int) -> None:
    """Set vertices within TOL of a 1-degree line exactly onto it."""
    src = work / "pieces" / f"{bx}_{by}.parquet"
    if not src.exists():
        return
    with _conn() as conn:
        t = conn.sql(f"SELECT id, src, ST_AsWKB(geom) AS wkb FROM '{src}'")
        t = t.to_arrow_table()

        def to_grid(xy: np.ndarray) -> np.ndarray:
            r = np.round(xy)
            return np.where(np.abs(xy - r) < TOL, r, xy)

        geoms = shapely.transform(shapely.from_wkb(t.column("wkb")), to_grid)
        moved = pa.table(
            {
                "id": t.column("id"),
                "src": t.column("src"),
                "wkb": pa.array(shapely.to_wkb(geoms), pa.binary()),
            }
        )
        conn.register("moved", moved)
        # A vertex moved onto the line can make a ring touch itself.
        conn.execute(f"""--sql
            COPY (
                SELECT id, src, CASE WHEN ST_IsValid(g) THEN g
                    ELSE ST_CollectionExtract(ST_MakeValid(g), 3) END AS geom
                FROM (
                    SELECT id, src, ST_SetCRS(ST_GeomFromWKB(wkb), 'OGC:CRS84') AS g
                    FROM moved
                )
            ) TO '{work / "canon" / f"{bx}_{by}.parquet"}' {PARQUET_OPTS}
        """)


def _seam_vertices(
    conn: DuckDBPyConnection, work: Path, src: str, bx: int, by: int
) -> None:
    """Vertices of this block and its neighbours on a grid line or a patch zone edge."""
    near = [
        str(p)
        for p in (work / src).glob("*.parquet")
        if abs(int(p.stem.split("_")[0]) - bx) <= BLOCK
        and abs(int(p.stem.split("_")[1]) - by) <= BLOCK
    ]
    conn.execute(f"""--sql
        CREATE TABLE v AS
        SELECT id, p, ST_X(p) AS x, ST_Y(p) AS y FROM (
            SELECT id, UNNEST(ST_Dump(ST_Points(geom))).geom AS p
            FROM read_parquet({near})
        )
        WHERE ST_X(p) BETWEEN {bx - TOL} AND {bx + BLOCK + TOL}
            AND ST_Y(p) BETWEEN {by - TOL} AND {by + BLOCK + TOL}
            AND (abs(ST_X(p) - round(ST_X(p))) < {TOL}
                OR abs(ST_Y(p) - round(ST_Y(p))) < {TOL})
    """)
    zones = work / "zones" / f"{bx}_{by}.parquet"
    if not zones.exists():
        return
    conn.execute(f"""--sql
        INSERT INTO v
        SELECT v.id, v.p, ST_X(v.p), ST_Y(v.p)
        FROM (SELECT id, UNNEST(ST_Dump(ST_Points(geom))).geom AS p FROM p) AS v
        JOIN read_parquet('{zones}') AS z
            ON ST_DWithin(v.p, z.geom, {TOL})
    """)


def _snap(work: Path, bx: int, by: int, *, first: bool) -> None:
    """Snap each piece to the seam vertices of other pieces in and around its block."""
    # Pass 1 snaps only to lower ids, so near-equal vertices collapse rather than
    # swap; pass 2 snaps to all, which then only inserts missing vertices.
    src, dest, cmp = ("canon", "snap1", "<") if first else ("snap1", "snapped", "!=")
    path = work / src / f"{bx}_{by}.parquet"
    if not path.exists():
        return
    with _conn() as conn:
        conn.execute(f"CREATE TABLE p AS SELECT * FROM read_parquet('{path}')")
        _seam_vertices(conn, work, src, bx, by)
        conn.execute(f"""--sql
            CREATE TABLE refs AS
            SELECT a.id, ST_Collect(list(DISTINCT v.p)) AS ref
            FROM (
                SELECT id, ST_Boundary(geom) AS b,
                    ST_XMin(geom) - {TOL} AS x0, ST_YMin(geom) - {TOL} AS y0,
                    ST_XMax(geom) + {TOL} AS x1, ST_YMax(geom) + {TOL} AS y1
                FROM p
            ) AS a
            JOIN v ON v.x BETWEEN a.x0 AND a.x1 AND v.y BETWEEN a.y0 AND a.y1
            WHERE v.id {cmp} a.id AND ST_DWithin(v.p, a.b, {TOL})
            GROUP BY a.id
        """)
        conn.execute(f"""--sql
            COPY (
                SELECT p.id, coalesce(ST_Snap(p.geom, r.ref, {TOL}), p.geom) AS geom
                FROM p LEFT JOIN refs AS r USING (id)
            ) TO '{work / dest / f"{bx}_{by}.parquet"}' {PARQUET_OPTS}
        """)


def _union(work: Path, blocks: list[tuple[int, int]], *, clean: bool = False) -> None:
    """Dissolve the snapped pieces of ``blocks`` into one land file."""
    paths = [work / "snapped" / f"{bx}_{by}.parquet" for bx, by in blocks]
    paths = [str(p) for p in paths if p.exists()]
    if not paths:
        return
    dest = work / "land" / ("+".join(f"{bx}_{by}" for bx, by in blocks) + ".parquet")
    union = """--sql
        COPY (SELECT UNNEST(ST_Dump(ST_CoverageUnion_Agg(geom))).geom AS geom FROM ({}))
        TO '{}' {}
    """
    with _conn() as conn:
        if not clean:
            try:
                src = f"SELECT geom FROM read_parquet({paths})"
                conn.execute(union.format(src, dest, PARQUET_OPTS))
            except InvalidInputException:
                logger.info("s2coast: %s incorrectly noded after snap", dest.stem)
            else:
                return
        logger.info("s2coast: cleaning coverage of %s", dest.stem)
        cleaned = f"""--sql
            SELECT UNNEST(ST_Dump(
                ST_CoverageClean(list(geom), {TOL}, {XY_TOLERANCE})
            )).geom AS geom
            FROM read_parquet({paths})
        """
        conn.execute(union.format(cleaned, dest, PARQUET_OPTS))


def _bad_seams(work: Path) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """Return neighbouring blocks with invalid coverage edges on their shared line."""
    edges = [
        ((x - BLOCK, y), (x, y), (x - 1e-6, y, x + 1e-6, y + BLOCK))
        for x in range(-180 + BLOCK, 180, BLOCK)
        for y in range(-90, 90, BLOCK)
    ] + [
        ((x, y - BLOCK), (x, y), (x, y - 1e-6, x + BLOCK, y + 1e-6))
        for x in range(-180, 180, BLOCK)
        for y in range(-90 + BLOCK, 90, BLOCK)
    ]
    bad = []
    with _conn() as conn:
        conn.execute(f"""--sql
            CREATE TABLE land AS
            SELECT geom, ST_XMin(geom) AS x0, ST_XMax(geom) AS x1,
                ST_YMin(geom) AS y0, ST_YMax(geom) AS y1
            FROM read_parquet('{work / "land" / "*.parquet"}')
        """)
        for a, b, (x0, y0, x1, y1) in edges:
            strip = f"ST_MakeEnvelope({x0}, {y0}, {x1}, {y1})"
            n = conn.execute(f"""--sql
                SELECT count(*) FROM (
                    SELECT UNNEST(ST_Dump(
                        ST_CoverageInvalidEdges(list(geom), {XY_TOLERANCE})
                    )).geom AS e
                    FROM land
                    WHERE x0 <= {x1} AND x1 >= {x0} AND y0 <= {y1} AND y1 >= {y0}
                        AND ST_Intersects(geom, {strip})
                )
                WHERE ST_Intersects(e, {strip})
            """).fetchall()[0][0]
            if n:
                bad.append((a, b))
    return bad


def _groups(pairs: list[tuple[tuple[int, int], tuple[int, int]]]) -> list[list]:
    """Group blocks joined by failing seams into connected sets."""
    parent: dict = {}

    def find(b: tuple[int, int]) -> tuple[int, int]:
        while parent.setdefault(b, b) != b:
            b = parent[b]
        return b

    for a, b in pairs:
        parent[find(a)] = find(b)
    groups: dict = {}
    for b in list(parent):
        groups.setdefault(find(b), []).append(b)
    return sorted(sorted(g) for g in groups.values())


def _check_land(work: Path) -> None:
    """Fail on block seams or land polygons that are still invalid."""
    if bad := _bad_seams(work):
        raise_issues([f"invalid seam {a} {b}" for a, b in bad], "s2coast_seams")
    with _conn() as conn:
        invalid = conn.execute(f"""--sql
            SELECT count(*) FROM read_parquet('{work / "land" / "*.parquet"}')
            WHERE NOT ST_IsValid(geom)
        """).fetchall()[0][0]
    if invalid:
        raise_issues([f"{invalid} invalid land polygons"], "s2coast_land")


def convert(d: Path, usgs: Path, dest: Path) -> None:
    """Write S2Coast land from folder ``d`` and World Polygons folder ``usgs``."""
    work = d / "work"
    rmtree(work, ignore_errors=True)
    for sub in ("pieces", "zones", "canon", "snap1", "snapped", "land"):
        (work / sub).mkdir(parents=True)
    db = work / "src.duckdb"
    _prep(d, usgs, db)
    blocks = [
        (bx, by) for bx in range(-180, 180, BLOCK) for by in range(-90, 90, BLOCK)
    ]
    for bx, by in blocks:
        _pieces(db, work, bx, by)
    for bx, by in blocks:
        _canon(work, bx, by)
    for first in (True, False):
        for bx, by in blocks:
            _snap(work, bx, by, first=first)
    for block in blocks:
        _union(work, [block])
    # Blocks cleaned on their own can disagree on a shared edge: redo them together.
    for group in _groups(_bad_seams(work)):
        for bx, by in group:
            (work / "land" / f"{bx}_{by}.parquet").unlink(missing_ok=True)
        _union(work, group, clean=True)
    _check_land(work)
    with _conn() as conn:
        conn.execute(f"""--sql
            COPY (
                SELECT row_number() OVER () AS "FID",
                    ST_SetCRS(geom, 'OGC:CRS84') AS geom
                FROM read_parquet('{work / "land" / "*.parquet"}')
            ) TO '{dest}' {PARQUET_OPTS}
        """)
    rmtree(work)
    logger.info("s2coast land: %d blocks", len(blocks))
