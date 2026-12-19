# AGENTS.md: FieldMaps International Administrative Boundaries

Guidance for AI agents and LLMs working with this catalog. This file supplements the README with practical, agent-oriented notes.

## Overview

Admin level 0 boundaries built from the U.S. Department of State's LSIB boundary lines, organized as `{license}/{view}/adm0-{polygons,lines,points}/`.

## Collections

- `cc0/` uses State Department World Polygons coastlines and is public domain (CC0-1.0). `odbl/` uses OpenStreetMap coastlines (ODbL-1.0). `ccby/` uses S2Coast-2023 coastlines with World Polygons fill (CC-BY-4.0, attribution required).
- `humanitarian/` groups disputed and autonomous areas with a neighbouring area. `disaggregated/` keeps them as separate features. Pick one view per analysis.
- `adm0-polygons`: areas. `adm0-lines`: land boundary lines, no coastlines. `adm0-points`: one label point per area, including areas that most maps leave unlabelled.
- `label_cd` / `label_nm` on polygons and points say where a label belongs: 1 Overview (every scale), 2 Detail (zoomed-in or local maps only), 3 None (no label by default). Filter points on `label_cd = 1` for a world map. pandas reads the text `None` as missing from XLSX, so filter on `label_cd`.

## Data access patterns

- Never combine files from `odbl/` with another folder in one query or output; the result falls under ODbL. Combining `ccby/` with `cc0/` falls under CC-BY-4.0.
- `adm0_id` is `{adm0_src}-{source date YYYYMMDD}`. Join across releases on `adm0_src`.
- Polygons have one row per row group. Filter on `adm0_src` to read one area, or on `iso3` to read every part of a country.

## License

CC0-1.0 under `cc0/`, ODbL-1.0 under `odbl/`, CC-BY-4.0 under `ccby/`. See each collection's `license` and attribution.
