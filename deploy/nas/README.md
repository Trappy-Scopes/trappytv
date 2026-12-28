# trappytv-server on the Synology NAS

One container that serves trappytv atlases in the browser, behind a login. It runs on the NAS (DS1621+), behind DSM's reverse proxy.

```
browser ─HTTPS─▶ DSM reverse proxy :8443 (WebSocket on) ─▶ 127.0.0.1:5006
                                                            trappytv-server (panel serve, login)
atlas folder (read-only) ──convert on demand──▶ cache folder on volume1
```

**What's in this folder:**

| File | Purpose |
|---|---|
| `Dockerfile` | `python:3.12-slim`, plus Panel, Bokeh, HoloViews, Datashader, pyarrow, pandas, h5py and PyTables, and the `trappytv` package (copied in before building, see below). |
| `requirements.txt` / `requirements.lock` | The packages, and the exact versions tested on 2026-12-21. |
| `compose.yaml` | The Container Manager project. |
| `.env.example` | Copy to `.env` and fill in. Keep it at permissions 600 and out of git. |
| `secrets/credentials.example.json` | Copy to `secrets/credentials.json`, the users and passwords for the login. Keep it out of git. |
| `app/start.sh` | The `panel serve` command line. |
| `app/infra.py` | Shared helpers: settings, the memory guard, the cache and its cleanup, the cell-set conversion (`trappytv.cellset`) and the in-memory cell shared by all sessions. |
| `app/server_setup.py` | Runs once at server start. Schedules the hourly cache cleanup and compiles Datashader's code. |
| `app/main.py` | The trappytv page: atlas picker and the Split, Whole and Ensemble views (TrappyTV in server mode). |

## Limits and safety

- **2 GB of RAM and 2 CPUs.** One server process, so the data isn't duplicated across processes.
- **Runs as the cache folder's owner** (`APP_UID`/`APP_GID`), never as root, with no Linux capabilities and `no-new-privileges`.
- **Read-only root filesystem.** Python and numba caches go to a 512 MB tmpfs at `/tmp`.
- **Atlases are mounted read-only.** Only `/cache` can be written.
- **The port is published on 127.0.0.1 only.** The way in is DSM's reverse proxy, and every page needs the login unless `LOGIN=off` is set in `.env` (then everyone who can reach the page can open the atlases). `/liveness` is always open, for the healthcheck.
- **Memory guard.** When the container's memory use, not counting file cache, is above `MEM_BUSY_FRACTION` of its limit, users see "Server busy" instead of a new load starting.
- **Cache cleanup.** It runs at start and hourly. It removes entries unused for `CACHE_TTL_H`, then the least recently used ones until the cache is under `CACHE_MAX_GB`. Entries are keyed on path, size and modification time, so a changed atlas is converted again.
- **One conversion at a time.** Conversion reads the HDF5 in 200k-row blocks, so it never holds the whole table.

## Setup on the NAS (DSM, as an administrator)

1. **Package Center:** install **Container Manager**.
2. **File Station:**
   - create `docker/trappytv-server/` and `docker/trappytv-server/cache/`;
   - copy this folder's contents into `docker/trappytv-server/`;
   - create `.env` from `.env.example` and `secrets/credentials.json` from the example.
3. **Find your user and group IDs** over SSH with `id <user>`, where the user owns `cache/`. Put them in `APP_UID` and `APP_GID`.
4. **Generate the cookie secret** and put it in `PANEL_COOKIE_SECRET`:
   ```
   python3 -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
5. **Container Manager** → Project → Create:
   - path `/volume1/docker/trappytv-server`;
   - use the existing `compose.yaml`;
   - Build.
6. **Control Panel → Login Portal → Advanced → Reverse Proxy → Create:**
   - Source: HTTPS, hostname `*`, port 8443.
   - Destination: HTTP, `localhost`, port 5016 (`HOST_PORT`; 5006 is already in use on this NAS).
   - Custom Header → Create → **WebSocket**.
   - Advanced Settings: raise the proxy read timeout, e.g. to 3600 s.
7. **Firewall:** if it is already on, allow TCP 8443 from `<your network, e.g. 10.0.0.0/16>`. If it is off, don't switch it on just for this: incomplete rules could cut the scopes off from the NAS.
8. **Check** that `https://<nas-address>:8443` shows the login page. `PUBLIC_ORIGIN` in `.env` must match the address in the browser exactly.
9. **Later:** point `ATLAS_DIR` at the real atlas folder. For atlases on the institute file server, use File Station → Tools → Mount Remote Folder, or a scheduled copy into a NAS folder.

**Updating from GitHub automatically:** `sudo sh install_auto_update.sh <atlas> [<atlas> ...]` puts the updater in `../trappytv-updater`, readable by root only. Then, in DSM: Control Panel > Task Scheduler > Create > Scheduled Task > User-defined script, user `root`, every minute, command `sh /volume1/docker/trappytv-updater/auto_update.sh`. It looks at GitHub every 5 minutes, or within a minute of pressing **Update** on the page. Each new commit on the `nas-server` branch is built and tested, and replaces the running version only if the test passes. The first page shows the deployed version; `update.log`, `build.log` and `test.log` in that folder say what happened.

- Everyone who can push to that branch can run code in the container. They cannot change the container's access to the NAS: `compose.yaml`, `Dockerfile` and the updater come from the NAS's own copies. After changing one of them, copy the files to the NAS and run the install again.
- Anyone who can open the page can press **Update**; it only installs what is already on the branch.
- The switch closes open sessions; reload the page to get the new version.
- To stop updates, disable the task. To go back, revert the commit on GitHub.

**Updating by hand, safely:** `sudo sh deploy.sh <atlas> [<atlas> ...]` builds the new version, runs `smoke_test.py` on those atlases, and switches over only if that passes. Without it:

**Updating:** Container Manager → the project → Stop → Build → Start. From a shell instead:
```
cd /volume1/docker/trappytv-server && sudo /usr/local/bin/docker-compose up -d --build
```

## Running it on another machine (e.g. an 8 GB Raspberry Pi)

The same files work on the Pi's ARM processor. The changes are:
- publish `<host-address>:5006:5006` instead of `127.0.0.1:5006:5006`;
- point the DSM reverse proxy at `<host-address>:5006`;
- on that machine, allow port 5006 only from the NAS (<nas-address>), with nftables.

## Tested (2026-12-21, Docker Desktop on the Mac, same limits)

| Check | Result |
|---|---|
| Container health | Healthy. Non-root, root filesystem read-only, `/atlases` read-only, `/cache` writable, no capabilities. Memory limit 2 GiB and CPU limit 2 in force. |
| Login | `/` redirects to `/login`; the shared login works. |
| 100k-row test atlas | Converted in 1.2 s; reopened from the cache in 0.2 s. |
| M8_2026_1_2.hd5 (622 MB HDF5, 1,169,337 points) | Converted in 4.7 s, to a 180 MB cache entry. Peak container memory 457 MiB. |
| Datashader plot | Zooming triggers a new server-side render. |
| Memory guard | With `MEM_BUSY_FRACTION=0.01`, Open shows "Server busy". |
| Cache cleanup | With `CACHE_TTL_H=0.001`, the old entry is removed at startup. |

**Not tested yet:** the DSM reverse proxy with WebSocket, HTTPS, the firewall, and the Synology kernel's cgroup v1 path in the memory guard. These need the NAS.

## The app

`app/main.py` opens an atlas with `infra.served_cell(rel)`:
1. `trappytv.cellset.ensure_cellset` exports the HDF5 cell set to `<cache>/<key>/` once: `manifest.yaml`, `tracks.parquet` (every column, plus `speed`), `xyr.parquet`, `fov.npy`, `metadata.json`.
2. `CellSet.as_cell(columns=VIEW_COLUMNS)` holds the few columns the views need over all splits, once per process for each open atlas (`CELLS_KEPT`, default 2), shared by every session.
3. `TrappyTV(cell)` sees the loader and runs in server mode: the split slider reloads one split on the server, and the whole view is drawn by Datashader. See `trappytv/serving.py`.

**Rebuilding** (the image needs a copy of the `trappytv` package next to `app/`):
```
cd <repo>/deploy/nas
COPYFILE_DISABLE=1 rsync -a --exclude .env --exclude 'secrets/credentials.json' --exclude .DS_Store --exclude __pycache__ ./ <user>@<host>:trappytv-server/
COPYFILE_DISABLE=1 rsync -a --delete --exclude __pycache__ --exclude .DS_Store ../../trappytv ../../analysis <user>@<host>:trappytv-server/
ssh <user>@<host> 'cd ~/trappytv-server && docker compose up -d --build'
```

Add packages to `requirements.txt`, rebuild, then refresh `requirements.lock`:
```
docker run --rm --entrypoint pip trappytv-server freeze
```
