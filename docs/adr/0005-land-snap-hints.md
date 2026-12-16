# 5. Snap land to LSIB vertices near configured hints

Date: 2026-12-16

## Status

Accepted

## Context

s2coast failed the `_04e` coverage check (`ST_CoverageInvalidEdges` at 1e-8°) between Colombia and Venezuela at -71.3337, 11.8504, on the Gulf of Venezuela coast. LSIB follows the coast there and crosses the S2Coast coastline dozens of times. At one crossing an LSIB vertex sits 6e-8° from an S2Coast segment:

| Source | x | y |
| --- | --- | --- |
| LSIB vertex | -71.33365150 | 11.85044140 |
| Nearest S2Coast vertex | -71.33368494 | 11.85044422 (3.4e-5° away) |

The clip left a sea gap under 1 mm wide and 22 m long between COL and VEN, the only invalid edge in the humanitarian polygons. The `LSIB_SNAP` hints of ADR 3 can't close it: they move LSIB onto land vertices within 1e-9°, and here the land has no vertex near the LSIB one.

## Decision

`LAND_SNAP` in `app/config.py` lists hint locations per land source. In `_02a`, after the LSIB snap, land polygons within `SNAP_WINDOW` (1e-3°) of each hint are snapped with `ST_Snap` to the LSIB vertices inside the window at `LAND_SNAP_TOL` (1e-7°), which inserts the LSIB vertex into the nearby land segment. The build fails if a snapped polygon turns invalid and logs a warning when a hint moves nothing.

## Consequences

s2coast passes `_04e` for both world views. The snap moves s2coast land by at most 1e-7° (about 1 cm) inside one 1e-3° window; usgs and osm have no `LAND_SNAP` hints and are untouched. A new near-miss of this kind shows up as a `_04e` coverage failure and gets a new hint.
