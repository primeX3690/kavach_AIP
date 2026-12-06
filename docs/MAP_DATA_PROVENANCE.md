# Offline map data provenance

## Included demo MBTiles

`data/mbtiles/gshhg-global-demo.mbtiles` is a low-resolution global reference basemap generated locally for this software demonstrator from the coastline and political-boundary datasets bundled with Matplotlib Basemap (`basemap-data`). Basemap documentation identifies GSHHG for coastlines and GMT-derived data for country boundaries. The `basemap-data` package states that these GSHHG-derived land/sea mask, coastline, lake, river and political-boundary assets are distributed under LGPL-3.0-or-later.

Sources: [Basemap geography documentation](https://matplotlib.org/basemap/stable/users/geography.html); [basemap-data license and package details](https://pypi.org/project/basemap-data/).

## Limitations

- This is a demo/reference basemap, not an agency-approved, surveyed, navigational, tactical, or operational map product.
- It contains coarse global coastlines and country boundaries only; it does not contain street networks, detailed terrain, buildings, current boundaries, restricted areas, sensor coverage, or authoritative operational overlays.
- It must not be used for route planning, targeting, navigation, border interpretation, or operational decisions.
- The MBTiles file is self-contained and the tile server does not fetch remote tiles.
- For operational use, the adopting authority must select and approve a dataset, validate its provenance, accuracy, update cadence, coordinate reference system, coverage, and redistribution terms.

## Build provenance

The raster tiles were rendered locally into PNG tiles at zoom levels 0–2 and stored in standard MBTiles SQLite schema with TMS row numbering.

Licence texts accompanying the source package are included under `licenses/basemap-data/` (`COPYING`, `COPYING.LESSER`, and related notices).
