"""Build final output points table per world view."""

from logging import getLogger

from duckdb import DuckDBPyConnection

logger = getLogger(__name__)


def main(conn: DuckDBPyConnection, land: str, world: str) -> None:
    """Compute a label point per polygon as its maximum inscribed circle center."""
    conn.execute(f"""--sql
        CREATE OR REPLACE TABLE "{land}_points_01_{world}" AS
        SELECT * REPLACE (ST_MaximumInscribedCircle(geom).center AS geom)
        FROM "{land}_polygons_01_p_{world}"
    """)
    logger.info("%s_%s", land, world)
