"""
trappytv-server infrastructure helpers, shared by all sessions of one server
process (this module is imported once; main.py runs once per browser session):

- settings from the environment (see .env.example)
- memory guard: container memory use from cgroup v2 or v1
- atlas listing, restricted to ATLAS_ROOT
- cache entries keyed by path + size + mtime, with last-used stamps
- sweep_cache(): TTL and size-limit eviction (scheduled by server_setup.py)
- cached_cellset() / served_cell(): HDF5 cell set -> Parquet cache entry
  (trappytv.cellset), and the shared in-memory cell the views read
"""

import hashlib
import os
import shutil
import threading
import time
from collections import OrderedDict
from pathlib import Path


# ── settings (environment, see .env.example) ─────────────────────────────────
ATLAS_ROOT = Path(os.environ.get("ATLAS_ROOT", "/atlases")).resolve()
CACHE_ROOT = Path(os.environ.get("CACHE_ROOT", "/cache")).resolve()
CACHE_MAX_BYTES = float(os.environ.get("CACHE_MAX_GB", "500")) * 1e9
CACHE_TTL_S = float(os.environ.get("CACHE_TTL_H", "24")) * 3600
MEM_BUSY_FRACTION = float(os.environ.get("MEM_BUSY_FRACTION", "0.75"))
ATLAS_SUFFIXES = (".hd5", ".h5", ".hdf5")
MAX_LISTED = 5000

# One per server process: this module is imported once, unlike main.py,
# which runs once per browser session.
CONVERT_LOCK = threading.Lock()


# ── memory guard ─────────────────────────────────────────────────────────────
def _read_int(path):
    try:
        return int(Path(path).read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return None


def _stat_value(path, key):
    try:
        for line in Path(path).read_text().splitlines():
            k, v = line.split()
            if k == key:
                return int(v)
    except (OSError, ValueError):
        pass
    return 0


def memory_fraction():
    """Container memory in use / limit, without page cache (as `docker stats`).

    cgroup v2 first, then v1 (the Synology kernel uses v1). None if unknown.
    """
    v2 = Path("/sys/fs/cgroup")
    if (v2 / "memory.current").exists():
        used = _read_int(v2 / "memory.current")
        limit_txt = (v2 / "memory.max").read_text().strip()
        if used is None or limit_txt == "max":
            return None
        used -= _stat_value(v2 / "memory.stat", "inactive_file")
        return used / int(limit_txt)
    v1 = Path("/sys/fs/cgroup/memory")
    used = _read_int(v1 / "memory.usage_in_bytes")
    limit = _read_int(v1 / "memory.limit_in_bytes")
    if used is None or limit is None or limit > 1 << 60:
        return None
    used -= _stat_value(v1 / "memory.stat", "total_inactive_file")
    return used / limit


def server_busy():
    frac = memory_fraction()
    return frac is not None and frac > MEM_BUSY_FRACTION


# ── atlases ──────────────────────────────────────────────────────────────────
def list_atlases():
    """Atlas files under ATLAS_ROOT, as paths relative to it."""
    found = []
    for dirpath, dirnames, filenames in os.walk(ATLAS_ROOT):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith((".", "#", "@")))
        for name in sorted(filenames):
            if name.lower().endswith(ATLAS_SUFFIXES) and not name.startswith("."):
                found.append(str(Path(dirpath, name).relative_to(ATLAS_ROOT)))
                if len(found) >= MAX_LISTED:
                    return found
    return found


def resolve_atlas(rel):
    """Only files inside ATLAS_ROOT, never arbitrary paths."""
    path = (ATLAS_ROOT / rel).resolve()
    if ATLAS_ROOT not in path.parents or not path.is_file():
        raise ValueError(f"not an atlas: {rel}")
    return path


# ── cache ────────────────────────────────────────────────────────────────────
def cache_key(path):
    st = path.stat()
    raw = f"{path.relative_to(ATLAS_ROOT)}|{st.st_size}|{st.st_mtime_ns}"
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def touch(entry):
    (entry / "last_used").write_text(str(time.time()))


def last_used(entry):
    try:
        return float((entry / "last_used").read_text())
    except (OSError, ValueError):
        return 0.0


def dir_bytes(entry):
    return sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())


def sweep_cache():
    """Drop entries unused for CACHE_TTL_S, then the oldest above CACHE_MAX_BYTES."""
    if not CACHE_ROOT.is_dir():
        return
    now = time.time()
    entries = []
    for entry in CACHE_ROOT.iterdir():
        if not entry.is_dir():
            continue
        if entry.name.startswith(".tmp-"):
            if now - entry.stat().st_mtime > 3600:  # abandoned conversion
                shutil.rmtree(entry, ignore_errors=True)
            continue
        if now - last_used(entry) > CACHE_TTL_S:
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entries.append(entry)
    total = sum(dir_bytes(e) for e in entries)
    for entry in sorted(entries, key=last_used):
        if total <= CACHE_MAX_BYTES:
            break
        total -= dir_bytes(entry)
        shutil.rmtree(entry, ignore_errors=True)


# ── cell sets: HDF5 -> Parquet cache (trappytv.cellset) ──────────────────────
# Columns every view needs over all splits; held once per process for each open
# atlas and shared by all sessions. Everything else is read one split at a time.
VIEW_COLUMNS = (
    "split", "particle", "scopeid", "frame", "gframe",
    "x", "y", "x_unrefined", "y_unrefined",
    "xf", "yf", "xf_11Hz", "yf_11Hz", "xf_3Hz", "yf_3Hz",
)
CELLS_KEPT = int(os.environ.get("CELLS_KEPT", "2"))
_cells = OrderedDict()            # cache key -> ServedCell, most recent last
_cells_lock = threading.Lock()


def cached_cellset(rel):
    """(CellSet, converted): the atlas's Parquet export, made first if needed.

    One conversion at a time per process; the export is written to a temporary
    folder and renamed, so a half-written entry is never used.
    """
    from trappytv.cellset import CellSet, ensure_cellset

    path = resolve_atlas(rel)
    dest = CACHE_ROOT / cache_key(path)
    try:
        cs = CellSet(dest)
        touch(dest)
        return cs, False
    except (OSError, ValueError, KeyError, TypeError):
        pass
    if not CONVERT_LOCK.acquire(blocking=False):
        raise RuntimeError("another atlas is being converted; try again in a minute")
    try:
        cs = ensure_cellset(path, dest)
        touch(dest)
        return cs, True
    finally:
        CONVERT_LOCK.release()


def served_cell(rel):
    """(cell for TrappyTV, converted). Shared by every session of this process."""
    cs, converted = cached_cellset(rel)
    key = cs.path.name
    with _cells_lock:
        cell = _cells.get(key)
        if cell is not None:
            _cells.move_to_end(key)
            return cell, converted
    cell = cs.as_cell(columns=VIEW_COLUMNS)
    with _cells_lock:
        _cells[key] = cell
        _cells.move_to_end(key)
        while len(_cells) > CELLS_KEPT:
            _cells.popitem(last=False)
    return cell, converted


def peak_rss_mib():
    """This process's peak resident memory (VmHWM), in MiB."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) / 1024
    except OSError:
        pass
    return None
