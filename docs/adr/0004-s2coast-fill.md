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

The OSM-sourced coastline is under ODbL whatever label the record carries, and fails each test of the OSMF "Substantial" guideline (over 100 features, systematic, repeated per build). A CC-BY-4.0 output can't include it.

Variants compared on five 10° windows:

| Variant | Norway S2Coast km² kept | OSM vertices left on coast (Norway, Alaska) |
| --- | --- | --- |
| keep all tiles | 87,541 of 87,541 | 13,549; 136,219 |
| replace OSM cells with World Polygons | 65,833 | 1; 41 |
| patch: World Polygons within 300 m of each OSM line | 87,426 | 1; 41 |
A single `ST_CoverageClean` over all 830,000 pieces (73M vertices) needed over 16 GB. On the Norway window, snapping each piece to the seam vertices of its neighbours gave 0 invalid edges and the same area as `ST_CoverageClean` (87,512.5 km²) in 2.6 s against about 13 s.

## Decision

`_01b_s2coast.convert` clips each tile to its cell, takes World Polygons for cells without a tile, for the ±180° columns, and for a `S2COAST_PATCH_M` (300 m) strip along each `OSM coastline` line, then works in 10° blocks: each piece is snapped with `ST_Snap` at 1e-9° to the vertices of other pieces lying on a 1° grid line or a strip edge, and each block is dissolved with `ST_CoverageUnion_Agg`.

## Consequences

`s2coast` land holds no OSM-derived edge and is published as CC-BY-4.0 in `catalog/ccby/`. Small islands that exist only as OSM outlines are missing where World Polygons has none. Where World Polygons sits further than 300 m from the OSM line, the strip edge shows as a cut in the coast. Land is split at 10° block edges, which `_03c` dissolves where borders cross. The build depends on the live World Polygons, so a new usgs release rebuilds `s2coast/land.parquet`.
