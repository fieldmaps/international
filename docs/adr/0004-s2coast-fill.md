# 4. Fill S2Coast with World Polygons per cell and along OSM coastline

Date: 2026-12-15

## Status

Accepted

## Context

S2Coast-2023 (Zenodo record 17092775, CC-BY-4.0) is a 10 m Sentinel-2 coastline published as 17,346 polygon tiles, one per 1° cell (`Location` names the lower-left corner, so `104E77N` is [104, 105] × [77, 78]). Measured on the 2025-09-11 release:

| Property | Measure |
| --- | --- |
| Tile extent | each tile runs about 0.0215° past its cell, so neighbours overlap (0.030 deg² between 103E77N and 104E77N) |
| Coverage | lat -56.53 to 77.72; lon stops at ±179.9997 |
| Cells with World Polygons land but no tile | 8,487 (Antarctica 6,562, Greenland 816, Canada 699, Russia 226, Svalbard 80, Iceland 43, South Georgia 14, about 25 small island spots) |
| `Polyline_diss.Source = 'OSM coastline'` | 342 cells, 84,640 km; 277 of the cells also have Sentinel-2 coastline |
| OSM lines on tile edges | all vertices within 1e-9° of the tile boundary in the 6 cells sampled |
| World Polygons offset from the OSM lines | median 14 to 31 m, p99 70 to 282 m, up to 5.6 km in SE Alaska and 2.2 km in Chile |
| Caspian Sea | tiles cover it as full land squares (51E41N is 9,470 km², the whole cell); World Polygons drops it as its only `DoS_WP_*` feature without a `WP_Name`, which touches 71 cells |
| Vertices near grid lines | tiles in the 0°E column carry vertices about 1e-10° east of the meridian |

The OSM-sourced coastline is under ODbL whatever label the record carries, and fails each test of the OSMF "Substantial" guideline (over 100 features, systematic, repeated per build). A CC-BY-4.0 output can't include it.

Variants compared on five 10° windows:

| Variant | Norway S2Coast km² kept | OSM vertices left on coast (Norway, Alaska) |
| --- | --- | --- |
| keep all tiles | 87,541 of 87,541 | 13,549; 136,219 |
| replace OSM cells with World Polygons | 65,833 | 1; 41 |
| patch: World Polygons within 300 m of each OSM line | 87,426 | 1; 41 |

A single `ST_CoverageClean` over all 830,000 pieces (73M vertices) needed over 16 GB. On the Norway window, snapping each piece to the seam vertices of its neighbours gave 0 invalid edges and the same area as `ST_CoverageClean` (87,512.5 km²) in 2.6 s against about 13 s. On the whole planet, a snap in both directions swaps near-equal vertex pairs instead of merging them: each block computes its own coastline crossing of a shared grid line, and the two points differed by 8e-11° on the meridian at 5.62°N. Buffering the OSM lines of a whole block at once ran out of memory (12.7 GB) in Tierra del Fuego, where one cell holds 0.8M line vertices.

Scratch global build on the 2025-09-11 release with 4 DuckDB threads: pieces about 4 min (228 s for the Tierra del Fuego block), each snap pass 16 min, union 1 min. Two blocks (Galápagos) stayed incorrectly noded after snapping and one block border failed the coverage check; `ST_CoverageClean` fixed both with no change in area. The result is 777,153 polygons, 70.5M vertices, 146.8M km², all valid.

## Decision

`_01b_s2coast.convert` clips each tile to its cell and takes World Polygons for cells without a tile, for the ±180° columns, for the cells touching the Caspian feature, and for a strip along each `OSM coastline` line, buffered one cell at a time by `S2COAST_PATCH_M` (300 m) converted to degrees of longitude, so the strip is at least 300 m wide and wider north-south at high latitude (about 600 m at 60°N). It then works in 10° blocks. Vertices within 1e-9° of a 1° grid line are set onto it. Each piece is snapped with `ST_Snap` at 1e-9° to the vertices of other pieces lying on a grid line or a strip edge, in two passes: the first only to pieces with a lower id, the second to all. Each block is dissolved with `ST_CoverageUnion_Agg`, after one `ST_CoverageClean` call where the union rejects the pieces as incorrectly noded. Neighbouring blocks with invalid coverage edges on their shared line are cleaned and dissolved together, and the build fails if any remain.

## Consequences

`s2coast` land holds no OSM-derived edge and is written to `catalog/ccby/` for a CC-BY-4.0 release. Small islands that exist only as OSM outlines are missing where World Polygons has none. Where World Polygons sits further than 300 m from the OSM line, the strip edge shows as a cut in the coast. Caspian coasts come from World Polygons. Land is split at 10° block edges, which `_03c` dissolves where borders cross. The build depends on the live World Polygons, so a new usgs release rebuilds `s2coast/land.parquet`.
