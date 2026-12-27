"""
cellset.py
──────────
Parquet export of a Trappy-Scopes cell set, for serving it from a web server.

AI-written (Claude, 2026-12-21), for the trappytv web app (deploy/nas).

A cell set (the HDF5 file CellView reads) is written to a folder:

    manifest.yaml      format_version, source file, scopeid, rows, splits, columns
    tracks.parquet     the trajectory table, every column, plus "speed"
    xyr.parquet        trap-centre trajectory (single-cell)   | xyr/<eid>.parquet (ensemble)
    fov.npy            first-frame snapshot (single-cell)     | fov/<eid>.npy     (ensemble)
    metadata.json      microscope / sample attributes         (dict, or dict per eid)
    counts.parquet     cell counts per split (optional)

The HDF5 is pandas "fixed" format, which cannot be read by column, so the export
streams it in row chunks (``chunk_rows``) and never holds the whole table. The
Parquet copy can then be read by column and by split (``CellSet.tracks``).

``CellSet.as_cell()`` returns an object that TrappyTV accepts like a CellView.
It also carries ``loader`` (the CellSet) and ``columns`` (every column in the
Parquet file), which switch TrappyTV into server mode: the views read one split
at a time from the loader instead of sending the whole table to the browser.

Rows match CellView: rows of failed splits are left out unless asked for, and
"speed" is computed the same way (np.gradient of x_unrefined / y_unrefined per
split and particle).

pyarrow is only needed here, and this module is only imported on demand, so the
notebook widget does not need it.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Iterable, Optional, Sequence

import h5py
import numpy as np
import pandas as pd

FORMAT_VERSION = 2   # 2: overlay columns (xf, yf, xf_11Hz, ...) added
SPEED_XYCOLS = ("x_unrefined", "y_unrefined")     # as CellView's default xycols
_SPEED_GROUPS = ("scopeid", "eid", "split", "particle")


# ── Export ────────────────────────────────────────────────────────────────────

def _tracks_key(h5) -> str:
    """'tracks' (current cell sets) or 'df' (older ones)."""
    for key in ("tracks", "df"):
        if key in h5:
            return key
    raise ValueError("no 'tracks' or 'df' table in this file")


def _is_ensemble(h5) -> bool:
    """CellView's rule: metadata is a group with no attributes of its own.

    A pandas-written single-cell metadata table is also a group, but it carries
    the pandas attributes, so it is not mistaken for an ensemble.
    """
    node = h5.get("metadata")
    return isinstance(node, h5py.Group) and not node.attrs.keys()


def _grouped_gradient_speed(df: pd.DataFrame, x: str, y: str, groups: list) -> np.ndarray:
    """hypot(np.gradient(x), np.gradient(y)) per group, as CellView._compute_speed.

    Vectorised over all groups at once. Groups of one row get NaN (np.gradient
    would raise there).
    """
    n = len(df)
    out = np.full(n, np.nan)
    if n == 0:
        return out
    if groups:
        codes = df.groupby(groups, sort=False, observed=True).ngroup().to_numpy()
    else:
        codes = np.zeros(n, dtype=np.int64)
    order = np.argsort(codes, kind="stable")   # keeps row order within a group
    c = codes[order]
    xs = df[x].to_numpy(dtype=float)[order]
    ys = df[y].to_numpy(dtype=float)[order]

    start = np.r_[True, c[1:] != c[:-1]]       # first row of each group
    end = np.r_[c[1:] != c[:-1], True]         # last row of each group

    def grad(v):
        g = np.empty_like(v)
        g[1:-1] = (v[2:] - v[:-2]) / 2.0
        g[0] = g[-1] = np.nan
        # one-sided differences at the ends of every group
        i = np.flatnonzero(start & ~end)
        g[i] = v[i + 1] - v[i]
        j = np.flatnonzero(end & ~start)
        g[j] = v[j] - v[j - 1]
        g[start & end] = np.nan
        # Every other row has both neighbours in its own group, so the central
        # difference above is right. A 2-row group gets the plain difference at
        # both rows, as np.gradient does.
        return g

    out[order] = np.hypot(grad(xs), grad(ys))
    return out


def _notebook_overlays(df, detect_outliers_local, drop_edge_nans_and_interpolate,
                       interpolate_large_uncertainty, mark_events_in_postprocess,
                       apply_sg_bf_on_xy) -> pd.DataFrame:
    """The overlay steps of render_for_web.ipynb on ``df``; events in .attrs."""
    from .cellview import CellView

    d = drop_edge_nans_and_interpolate(df, inputs=["x_unrefined", "y_unrefined"],
                                       outputs=["xf_", "yf_"], max_length=3)
    # As the notebook: events are found on cell() (CellView's reliable and
    # high-ep filters), and their row positions applied to the full table.
    view = SimpleNamespace(dfs={"tracks": d}, _log=lambda *a: None)
    events = detect_outliers_local(CellView.__call__(view), xcol="xf_", ycol="yf_",
                                   no_tbins=500)
    d = mark_events_in_postprocess(d, events=events, inputs=["postprocess"],
                                   outputs=["postprocess"])
    d = interpolate_large_uncertainty(d, events=events, inputs=["xf_", "yf_", "postprocess"],
                                      outputs=["xf", "yf", "postprocess"])
    d = d.join(apply_sg_bf_on_xy(d, inputs=["xf", "yf"], outputs=["xf_11Hz", "yf_11Hz"],
                                 window_length=3, polyorder=2))
    d = d.join(apply_sg_bf_on_xy(d, inputs=["xf_11Hz", "yf_11Hz"],
                                 outputs=["xf_3Hz", "yf_3Hz"], window_length=7, polyorder=3))
    d.attrs["events"] = events
    return d


def _overlay_columns(small: pd.DataFrame, failed: np.ndarray, speed: np.ndarray, log) -> tuple:
    """The notebooks' overlay columns, made with the same analysis/ functions.

    The steps and settings of examples/render_for_web.ipynb, on the kept rows
    (as CellView's tracks) of a single-cell set:
      x_unrefined, y_unrefined -> xf_, yf_   drop_edge_nans_and_interpolate(max_length=3)
      outlier events                         detect_outliers_local(no_tbins=500) on
                                             CellView's default filtered view, cell()
      xf_, yf_ -> xf, yf, postprocess        mark_events_in_postprocess, interpolate_large_uncertainty
      xf, yf -> xf_11Hz, yf_11Hz             apply_sg_bf_on_xy(window_length=3, polyorder=2)
      xf_11Hz, yf_11Hz -> xf_3Hz, yf_3Hz     apply_sg_bf_on_xy(window_length=7, polyorder=3)
    The notebook drops the rows before the first and after the last valid
    position; here those rows stay, with no overlay values.

    Returns ({column: array over all rows}, note). Empty when the analysis
    package or the needed columns are missing.
    """
    need = ("x_unrefined", "y_unrefined", "ep_unrefined")
    if not all(c in small.columns for c in need):
        return {}, f"not computed: needs {', '.join(need)}"
    try:
        from analysis.outliers import (
            detect_outliers_local, drop_edge_nans_and_interpolate,
            interpolate_large_uncertainty, mark_events_in_postprocess,
        )
        from analysis.sg import apply_sg_bf_on_xy
    except ImportError as exc:
        return {}, f"not computed: {exc}"

    kept = np.flatnonzero(~failed)
    cols = list(need) + (["split"] if "split" in small.columns else [])
    df = small.loc[kept, cols].reset_index(drop=True)
    df["speed"] = speed[kept]
    starts = [df[c].first_valid_index() for c in need[:2]]
    if any(v is None for v in starts):
        return {}, "not computed: no valid positions"
    lo = max(starts)

    # The notebooks run pandas 2. pandas 3 stores the "postprocess" labels as
    # an Arrow string column, where each of the thousands of per-event writes
    # rewrites the whole column (20+ s for M8), so use pandas 2's strings here.
    try:
        string_opt = pd.option_context("future.infer_string", False)
    except Exception:
        string_opt = contextlib.nullcontext()
    try:
        with string_opt:
            d = _notebook_overlays(df, detect_outliers_local, drop_edge_nans_and_interpolate,
                                   interpolate_large_uncertainty, mark_events_in_postprocess,
                                   apply_sg_bf_on_xy)
        events = d.attrs["events"]
    except Exception as exc:          # keep the export; the views hide the overlays
        log("WARN", f"overlays: {exc}")
        return {}, f"not computed: {type(exc).__name__}: {exc}"

    rows = kept[lo: lo + len(d)]      # the kept rows d covers, in the whole table
    out = {}
    for c in ("xf", "yf", "xf_11Hz", "yf_11Hz", "xf_3Hz", "yf_3Hz"):
        a = np.full(len(small), np.nan)
        a[rows] = d[c].to_numpy(dtype=float)
        out[c] = a
    pp = np.full(len(small), None, dtype=object)
    pp[rows] = d["postprocess"].to_numpy(dtype=object)
    out["postprocess"] = pp
    log("OVERLAYS", f"{len(events)} events, "
        f"{sum(e['type'] == 'large_uncertainty' for e in events)} interpolated")
    return out, f"computed: {len(events)} outlier events"


def _to_arrow(chunk: pd.DataFrame, schema=None):
    import pyarrow as pa

    chunk = chunk.reset_index(drop=True)
    for col in chunk.columns:
        if chunk[col].dtype == object:
            s = chunk[col]
            chunk[col] = s.where(s.isna(), s.astype(str))
    if schema is None:
        table = pa.Table.from_pandas(chunk, preserve_index=False)
        # columns that are all-null in the first chunk: store them as strings
        fields = [pa.field(f.name, pa.string()) if pa.types.is_null(f.type) else f
                  for f in table.schema]
        schema = pa.schema(fields).remove_metadata()
    table = pa.Table.from_pandas(chunk, schema=schema, preserve_index=False)
    return table, schema


def export_cellset(h5_path, dest, chunk_rows: int = 200_000, row_group_rows: int = 50_000,
                   log=None) -> Path:
    """Write the cell set at ``h5_path`` to the folder ``dest`` (see module doc).

    Two streamed passes over the tracks table: the first computes "speed"
    (it needs whole groups), the second writes tracks.parquet. Peak memory is
    about one chunk of rows plus five float columns of the whole table.
    """
    import pyarrow.parquet as pq
    import yaml

    log = log or (lambda *a: None)
    h5_path, dest = Path(h5_path), Path(dest)
    dest.mkdir(parents=True, exist_ok=True)

    with h5py.File(h5_path, "r") as h5:
        key = _tracks_key(h5)
        ensemble = _is_ensemble(h5)
        nrows = int(h5[key]["axis1"].shape[0]) if "axis1" in h5[key] else None
        fov_node = h5.get("fov")
        fovs = {}
        if isinstance(fov_node, h5py.Dataset):
            fovs[None] = fov_node[()]
        elif isinstance(fov_node, h5py.Group):
            for k in fov_node:
                if isinstance(fov_node[k], h5py.Dataset):
                    fovs[k] = fov_node[k][()]
        xyr_keys = []
        if "xyr" in h5:
            xyr_keys = ([f"xyr/{k}" for k in h5["xyr"].keys()]
                        if ensemble else ["xyr"])
    if nrows is None:
        nrows = pd.read_hdf(h5_path, key).shape[0]   # unusual layout: read it once

    # ── pass 1: the columns speed needs ───────────────────────────────────────
    parts = []
    for start in range(0, nrows, chunk_rows):
        chunk = pd.read_hdf(h5_path, key, start=start, stop=min(start + chunk_rows, nrows))
        keep = [c for c in (*_SPEED_GROUPS, *SPEED_XYCOLS, "ep_unrefined", "failed_split")
                if c in chunk.columns]
        parts.append(chunk[keep])
        del chunk
    small = pd.concat(parts, ignore_index=True)
    del parts
    failed = (small["failed_split"].to_numpy(dtype=bool)
              if "failed_split" in small.columns else np.zeros(len(small), bool))
    speed = np.full(len(small), np.nan)
    if all(c in small.columns for c in SPEED_XYCOLS):
        ok = small[~failed]
        groups = [c for c in _SPEED_GROUPS if c in ok.columns]
        speed[~failed] = _grouped_gradient_speed(ok, *SPEED_XYCOLS, groups)
        log("SPEED", f"grouped by {groups}")
    splits, rows_per_split = [], {}
    if "split" in small.columns:
        counts = small.loc[~failed, "split"].value_counts().sort_index()
        splits = [int(s) if float(s).is_integer() else float(s) for s in counts.index]
        rows_per_split = {str(s): int(n) for s, n in zip(splits, counts.to_numpy())}
    sorted_by_split = bool("split" in small.columns and small["split"].is_monotonic_increasing)
    overlays, overlay_note = {}, "ensemble: not computed"
    if not ensemble:
        overlays, overlay_note = _overlay_columns(small, failed, speed, log)
    del small

    # ── pass 2: write every column, plus speed ────────────────────────────────
    writer, schema, columns = None, None, None
    try:
        for start in range(0, nrows, chunk_rows):
            stop = min(start + chunk_rows, nrows)
            chunk = pd.read_hdf(h5_path, key, start=start, stop=stop)
            if "speed" not in chunk.columns:
                chunk["speed"] = speed[start:stop]
            for name, values in overlays.items():
                if name not in chunk.columns:
                    chunk[name] = values[start:stop]
            table, schema = _to_arrow(chunk, schema)
            if writer is None:
                columns = list(table.schema.names)
                writer = pq.ParquetWriter(dest / "tracks.parquet", schema, compression="zstd")
            writer.write_table(table, row_group_size=row_group_rows)
            del chunk, table
            log("WRITE", f"{stop:,}/{nrows:,} rows")
    finally:
        if writer is not None:
            writer.close()

    # ── the small parts ───────────────────────────────────────────────────────
    for k in xyr_keys:
        out = dest / (k + ".parquet")
        out.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(_to_arrow(pd.read_hdf(h5_path, k))[0], out)
    for k, arr in fovs.items():
        out = dest / ("fov.npy" if k is None else f"fov/{k}.npy")
        out.parent.mkdir(parents=True, exist_ok=True)
        np.save(out, arr)

    metadata = None
    try:
        with pd.HDFStore(h5_path, "r") as store:
            if ensemble:
                metadata = {k.split("/")[-1]: store[k].iloc[0].to_dict()
                            for k in store.keys() if k.startswith("/metadata/")}
            elif "/metadata" in store.keys():
                metadata = store["/metadata"].iloc[0].to_dict()
            if "/counts" in store.keys():
                pq.write_table(_to_arrow(store["/counts"])[0], dest / "counts.parquet")
    except Exception as exc:   # metadata is optional; keep the rest
        log("WARN", f"metadata: {exc}")
    if metadata is not None:
        (dest / "metadata.json").write_text(json.dumps(metadata, default=str, indent=1))

    scopeid = None
    if isinstance(metadata, dict) and not ensemble:
        scopeid = metadata.get("scopeid")
    manifest = {
        "format_version": FORMAT_VERSION,
        "source": h5_path.name,
        "source_key": key,
        "scopeid": str(scopeid) if scopeid is not None else h5_path.stem,
        "ensemble": bool(ensemble),
        "rows": int(nrows),
        "rows_kept": int((~failed).sum()),
        "sorted_by_split": sorted_by_split,
        "splits": splits,
        "rows_per_split": rows_per_split,
        "columns": columns,
        "speed": {"from": list(SPEED_XYCOLS), "method": "np.gradient per split/particle"},
        "overlays": {"columns": sorted(overlays), "note": overlay_note},
    }
    (dest / "manifest.yaml").write_text(yaml.safe_dump(manifest, sort_keys=False))
    return dest


# ── Reading ───────────────────────────────────────────────────────────────────

class CellSet:
    """A cell set exported by ``export_cellset``, read by column and by split."""

    def __init__(self, path):
        import yaml

        self.path = Path(path)
        self.manifest = yaml.safe_load((self.path / "manifest.yaml").read_text())
        if self.manifest.get("format_version") != FORMAT_VERSION:
            raise ValueError(f"cell set format {self.manifest.get('format_version')}, "
                             f"expected {FORMAT_VERSION}: export it again")
        self.scopeid: str = self.manifest["scopeid"]
        self.ensemble: bool = self.manifest["ensemble"]
        self.splits: list = list(self.manifest["splits"])
        self._tracks_path = self.path / "tracks.parquet"
        self._file_columns: list = list(self.manifest["columns"])
        # scopeid is added as a constant column when the table has none, so the
        # ensemble view also works on a single-cell set.
        self.columns: list = self._file_columns + (
            [] if "scopeid" in self._file_columns else ["scopeid"])

    def __repr__(self):
        return (f"CellSet({self.scopeid!r}, rows={self.manifest['rows_kept']:,}, "
                f"splits={len(self.splits)}, columns={len(self.columns)})")

    # -- tracks ---------------------------------------------------------------

    def _finish(self, df: pd.DataFrame, columns, include_failed: bool) -> pd.DataFrame:
        if not include_failed and "failed_split" in df.columns:
            df = df[~df["failed_split"].astype(bool)]
            if columns is not None and "failed_split" not in columns:
                df = df.drop(columns="failed_split")
        if "scopeid" not in self._file_columns and (columns is None or "scopeid" in columns):
            df = df.assign(scopeid=pd.Categorical([self.scopeid] * len(df)))
        return df.reset_index(drop=True)

    def _file_cols(self, columns):
        if columns is None:
            return None
        cols = [c for c in dict.fromkeys(columns) if c in self._file_columns]
        if "failed_split" in self._file_columns and "failed_split" not in cols:
            cols.append("failed_split")
        return cols

    def tracks(self, columns: Optional[Sequence[str]] = None,
               splits: Optional[Iterable] = None, include_failed: bool = False) -> pd.DataFrame:
        """Rows of the trajectory table, as CellView's ``dfs["tracks"]``.

        columns : only these columns (missing ones are ignored); all by default.
        splits  : only rows of these splits. Only the row groups that can hold
                  them are read.
        """
        import pyarrow.parquet as pq

        filters = None
        if splits is not None:
            filters = [("split", "in", list(splits))]
        table = pq.read_table(self._tracks_path, columns=self._file_cols(columns),
                              filters=filters)
        return self._finish(table.to_pandas(), columns, include_failed)

    def sample(self, step: int, columns: Optional[Sequence[str]] = None) -> pd.DataFrame:
        """Every ``step``-th kept row (as ``tracks()[::step]``), read row group by row group.

        Only the sampled rows are converted to pandas, so memory stays near one
        row group (Arrow) plus the sample.
        """
        import pyarrow as pa
        import pyarrow.compute as pc
        import pyarrow.parquet as pq

        step = max(int(step), 1)
        pf = pq.ParquetFile(self._tracks_path)
        cols = self._file_cols(columns)
        parts, offset = [], 0
        for i in range(pf.num_row_groups):
            rg = pf.read_row_group(i, columns=cols)
            if "failed_split" in rg.column_names:
                rg = rg.filter(pc.invert(pc.fill_null(rg["failed_split"], False)))
            first = (-offset) % step
            offset += rg.num_rows
            if first < rg.num_rows:
                parts.append(rg.take(pa.array(range(first, rg.num_rows, step))))
            del rg
        pa.default_memory_pool().release_unused()
        if not parts:
            return self.tracks(columns=columns, splits=[])
        table = pa.concat_tables(parts)
        return self._finish(table.to_pandas(), columns, include_failed=True)

    # -- the small parts ------------------------------------------------------

    @property
    def xyr(self):
        import pyarrow.parquet as pq

        if (self.path / "xyr.parquet").exists():
            return pq.read_table(self.path / "xyr.parquet").to_pandas()
        if (self.path / "xyr").is_dir():
            return {p.stem: pq.read_table(p).to_pandas()
                    for p in sorted((self.path / "xyr").glob("*.parquet"))}
        return None

    @property
    def fov(self):
        if (self.path / "fov.npy").exists():
            return np.load(self.path / "fov.npy")
        if (self.path / "fov").is_dir():
            return {p.stem: np.load(p) for p in sorted((self.path / "fov").glob("*.npy"))}
        return None

    @property
    def metadata(self):
        p = self.path / "metadata.json"
        return json.loads(p.read_text()) if p.exists() else None

    @property
    def counts(self):
        import pyarrow.parquet as pq

        p = self.path / "counts.parquet"
        return pq.read_table(p).to_pandas() if p.exists() else None

    def as_cell(self, columns: Optional[Sequence[str]] = None) -> "ServedCell":
        """A cell object for TrappyTV, in server mode.

        ``columns`` limits the table held in memory (``cell.dfs["tracks"]``) to
        what the views need over all splits; the views still read every column
        of the split on show from the loader.
        """
        return ServedCell(self, columns)


class ServedCell:
    """What TrappyTV reads from a CellView, backed by a CellSet (see as_cell)."""

    def __init__(self, cellset: CellSet, columns=None):
        self.loader = cellset
        self.columns = list(cellset.columns)
        self.scopeid = cellset.scopeid
        self.ensemble = cellset.ensemble
        self.dfs = {"tracks": cellset.tracks(columns=columns), "xyr": cellset.xyr}
        self.fov = cellset.fov
        self.metadata = cellset.metadata
        self.counts = cellset.counts


def ensure_cellset(h5_path, cache_dir, log=None) -> CellSet:
    """Export ``h5_path`` into ``cache_dir`` unless a current export is there."""
    cache_dir = Path(cache_dir)
    try:
        return CellSet(cache_dir)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    tmp = cache_dir.with_name(f".tmp-{cache_dir.name}-{os.getpid()}")
    shutil.rmtree(tmp, ignore_errors=True)
    export_cellset(h5_path, tmp, log=log)
    shutil.rmtree(cache_dir, ignore_errors=True)
    os.replace(tmp, cache_dir)
    return CellSet(cache_dir)
