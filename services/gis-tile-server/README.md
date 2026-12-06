# Offline MBTiles tile server

Read-only, standard-library HTTP server for raster MBTiles. It does not fetch tiles from public internet services. A low-resolution, non-operational GSHHG-derived demo dataset is bundled at `data/mbtiles/gshhg-global-demo.mbtiles`.

## Prepare a basemap
1. Obtain an MBTiles raster package from an approved provider/source and verify its licence, attribution, geographic coverage and permitted offline use.
2. For the bundled demo, use `data/mbtiles/gshhg-global-demo.mbtiles`. For an approved external dataset, set `MBTILES_PATH` to the supplied file.
3. Check it contains `metadata` and `tiles` tables and image tiles (`png` or `jpg`). Vector/PBF MBTiles are not rendered by the current canvas frontend.

## Run locally
```bash
python services/gis-tile-server/src/gis_tile_server/server.py --mbtiles data/mbtiles/gshhg-global-demo.mbtiles
```
Health: `http://127.0.0.1:8090/health`; metadata/attribution: `http://127.0.0.1:8090/metadata`; XYZ tile: `/tiles/{z}/{x}/{y}.png`.
MBTiles TMS row numbering is converted to XYZ. The service is read-only and validates z/x/y bounds.

## Docker Compose
The root compose file includes `gis-tiles`. Create the host directory and mount the approved MBTiles file read-only. Do not commit proprietary or licensed map data into this repository.

## Attribution
The frontend reads the MBTiles `metadata` endpoint and displays its `name` and `attribution`. The bundled demo basemap is low-resolution and reference-only; use a separately approved dataset for any operational context. Configure `KAVACH_TILE_URL` and `KAVACH_TILE_METADATA_URL` in `frontend/config.js` to use a reachable host for remote browser clients; `127.0.0.1` is suitable only when the browser and tile server are on the same machine.

The bundled file is a low-resolution reference-only map, not an agency-approved or operational map. See `docs/MAP_DATA_PROVENANCE.md`.
