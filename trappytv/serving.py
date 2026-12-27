"""
serving.py
──────────
Server mode for TrappyTV: the views when the widget runs on a Bokeh/Panel server.

AI-written (Claude, 2026-12-21), for the trappytv web app (deploy/nas).

Server mode is on when the cell comes from ``CellSet.as_cell()`` (it has a
``loader``). Notebook mode (a CellView) never reaches this code.

What changes in server mode
---------------------------
- view_split / view_ensemble: the browser gets one split only. The split slider
  calls back to Python (on release), which reads that split from the loader and
  replaces the sources: points, overlays, trap circle, histograms, speed lines.
  Every CustomJS control (columns, colours, sizes, checkboxes, selection
  histograms) works as before, since it only acts on the split in the browser.
- view_all: looks like the notebook's (grey path through every point, every
  ``sample``-th point coloured by frame; the web app uses 1, all points; grey background lines in the side
  panels), but the main layers are images drawn by Datashader on the server and
  re-rendered on zoom, pan, X/Y or colour change, and the background lines are
  decimated. About 20k rows go to the browser for hover and selection.
"""

from __future__ import annotations

import contextlib
import logging
import math
from typing import Callable, Optional

import numpy as np
import pandas as pd
from bokeh.events import RangesUpdate, Reset
from bokeh.models import ColumnDataSource, CustomJS
from bokeh.palettes import Viridis256
from bokeh.transform import transform

log = logging.getLogger("trappytv.serving")

_RASTER_PX = 800   # Datashader canvas size when the plot size is unknown


def _bin_density(vals, bi: dict, frac: bool = False) -> list:
    """The JS bin_vals of the split callbacks, in numpy: density per bin."""
    v = np.asarray(vals, dtype=float)
    v = v[np.isfinite(v)]
    if frac:
        v = v - np.floor(v)
    n, width = int(bi["n"]), float(bi["width"])
    top = np.zeros(n)
    if width > 0 and len(v):
        b = np.floor((v - float(bi["min"])) / width).astype(np.int64)
        b = b[(b >= 0) & (b < n)]
        if len(b):
            top = np.bincount(b, minlength=n).astype(float)
            top /= len(b) * width
    return top.tolist()


def _grow_points(agg: np.ndarray, at_least: int = 0) -> np.ndarray:
    """Widen each point by 1 or 2 px per side while few pixels are filled.

    ``at_least``: px per side to widen in any case (the Size slider).

    Only empty pixels are written, so no point hides another one.
    """
    agg = np.array(agg, dtype=float)
    filled = np.isfinite(agg).mean()
    for _ in range(max(at_least, 2 if filled < 0.01 else 1 if filled < 0.04 else 0)):
        for axis in (0, 1):
            src = agg.copy()
            for to, frm in ((slice(1, None), slice(None, -1)), (slice(None, -1), slice(1, None))):
                to, frm = ((to,), (frm,)) if axis == 0 else ((slice(None), to), (slice(None), frm))
                dst = agg[to]                       # a view: writes go to agg
                empty = np.isnan(dst)
                dst[empty] = src[frm][empty]
    return agg


class ServerViews:
    """Mixin for TrappyTV: server-mode callbacks and the Datashader whole view."""

    # ── Python callbacks, registered once per widget ─────────────────────────

    def _init_server(self) -> None:
        """Register one dispatcher per event; each view sets what it calls.

        Bokeh has no way to remove a Python event callback, so the dispatchers
        stay and the view methods swap the handlers they call.
        """
        self._on_split: Optional[Callable[[int], None]] = None
        self._on_ranges: Optional[Callable] = None
        self._zoom: Optional[tuple] = None     # what the user zoomed to; None: everything
        self._on_xy: Optional[Callable[[], None]] = None
        self._on_color: Optional[Callable[[str], None]] = None
        self.raster_line_renderer = self.raster_points_renderer = None
        self.raster_line_source = self.raster_points_source = None
        self.dense_renderer = self.dense_source = None
        self.legend_mark = None
        self.raster_overlays: list = []        # whole view: one dict per overlay
        self._on_overlays: Optional[Callable[[], None]] = None
        self._on_size: Optional[Callable[[], None]] = None

        def guarded(fn, *args):
            try:
                with self.batched():
                    fn(*args)
            except Exception:          # keep the session alive, report in the log
                log.exception("trappytv server callback failed")

        self.split_slider.on_change(
            "value_throttled",
            lambda attr, old, new: self._on_split and guarded(self._on_split, int(round(new))),
        )
        self.fig.on_event(
            RangesUpdate, lambda event: self._on_ranges and guarded(self._on_ranges, event))
        # The browser keeps its zoom when the view changes, so remember it in
        # every view. A reset sends its ranges first and then Reset.
        self.fig.on_event(RangesUpdate, lambda e: setattr(self, "_zoom", (e.x0, e.x1, e.y0, e.y1)))
        self.fig.on_event(Reset, lambda e: setattr(self, "_zoom", None))
        for sel in (self.x_select, self.y_select):
            sel.on_change("value", lambda attr, old, new: self._on_xy and guarded(self._on_xy))
        self.color_select.on_change(
            "value", lambda attr, old, new: self._on_color and guarded(self._on_color, new))
        for slider in (self.size_slider, self.overlay_size_slider):
            if slider is not None:
                slider.on_change(
                    "value_throttled", lambda attr, old, new: self._on_size and guarded(self._on_size))
        if self.checkboxes is not None:
            self.checkboxes.on_change(
                "active", lambda attr, old, new: self._on_overlays and guarded(self._on_overlays))

    def batched(self):
        """Context for many model changes at once (wrap view_* calls in it).

        Bokeh recomputes the document's model graph after every change, which
        takes about 0.25 s each on a Raspberry Pi; frozen, it does so once.
        """
        doc = self.layout.document
        return doc.models.freeze() if doc is not None else contextlib.nullcontext()

    def _clear_renderers(self) -> None:
        if self.loader is not None:
            self._on_split = self._on_ranges = self._on_xy = self._on_color = None
            self._on_overlays = self._on_size = None
            for r in (self.raster_line_renderer, self.raster_points_renderer,
                      self.dense_renderer, self.legend_mark, *(o["renderer"] for o in self.raster_overlays)):
                if r is not None and r in self.fig.renderers:
                    self.fig.renderers.remove(r)
            self.raster_line_renderer = self.raster_points_renderer = None
            self.dense_renderer = self.dense_source = None
            self.raster_overlays = []
            self.legend_mark = None
        super()._clear_renderers()

    def _serve_split(self, updater: Callable[[int], None]) -> None:
        self._on_split = updater

    # ── split view ────────────────────────────────────────────────────────────

    def _update_trap(self, split_val) -> None:
        xyr = self.xyr
        if (self.trap_source is None or self._trap_radius_col is None
                or xyr is None or not hasattr(xyr, "columns") or "split" not in xyr.columns):
            return
        rows = xyr[xyr["split"] == split_val]
        if len(rows):
            self.trap_source.data = {
                "xc": rows["xc"].tolist(),
                "yc": rows["yc"].tolist(),
                "radius": rows[self._trap_radius_col].tolist(),
            }

    def _update_hists(self, nd: pd.DataFrame, hist_sources: list, bin_info: dict) -> None:
        for i, spec in enumerate(self._hist_specs):
            bi = bin_info.get(str(i))
            if not bi or i >= len(hist_sources):
                continue
            if spec["type"] == "subpix":
                if spec["col"] not in nd.columns:
                    continue
                hist_sources[i].data = {"left": bi["left"], "right": bi["right"],
                                        "top": _bin_density(nd[spec["col"]], bi, frac=True)}
            elif spec["type"] == "residual":
                if not all(c in nd.columns for c in
                           (spec["xraw"], spec["yraw"], spec["xfilt"], spec["yfilt"])):
                    continue
                rx = nd[spec["xraw"]].to_numpy(float) - nd[spec["xfilt"]].to_numpy(float)
                ry = nd[spec["yraw"]].to_numpy(float) - nd[spec["yfilt"]].to_numpy(float)
                hist_sources[i].data = {"left": bi["left"], "right": bi["right"],
                                        "xtop": _bin_density(rx, bi),
                                        "ytop": _bin_density(ry, bi)}

    def _update_overlays(self, data: dict, overlay_xcols, overlay_ycols) -> None:
        for src, xc, yc in zip(self.overlay_sources, overlay_xcols, overlay_ycols):
            src.data = {xc: data.get(xc, []), yc: data.get(yc, [])}

    def _split_view_updater(self, frame_col, overlay_xcols, overlay_ycols,
                            hist_sources, bin_info, title) -> Callable[[int], None]:
        """What the split slider does in view_split (the JS split_cb, in Python)."""
        source, mapper = self.source, self.color_mapper

        def update(idx: int) -> None:
            split_val = self.split_values[idx]
            nd = self._split_frame(split_val)
            data = ColumnDataSource.from_df(nd)
            source.selected.indices = []
            source.data = data
            if frame_col in nd.columns and len(nd):
                mapper.low = float(nd[frame_col].min())
                mapper.high = float(nd[frame_col].max())
            self._update_overlays(data, overlay_xcols, overlay_ycols)
            self._update_trap(split_val)
            self._update_hists(nd, hist_sources, bin_info)
            self.split_no = idx
            self.split_slider.title = f"Split ({split_val})"
            self.fig.title.text = title(split_val)

        return update

    # ── ensemble view ─────────────────────────────────────────────────────────

    def _prepare_ensemble_split(self, split_val, xycols, smooth_window: int,
                                exclude_open: bool) -> dict:
        """_prepare_ensemble for one split (server mode): same colours, same speed."""
        if split_val is None:
            split_val = self.split_values[0]
        if not hasattr(self, "_ens_palette"):
            self._ens_palette = self._ensemble_palette(self.df)
        palette = self._ens_palette

        mode_df = self._split_frame(split_val)
        if exclude_open and "trap_open" in mode_df.columns:
            mode_df = mode_df[mode_df["trap_open"] != True]   # noqa: E712 (as notebook mode)
        combos = mode_df[["split", "particle", "scopeid"]].drop_duplicates().copy()
        combos["color"] = [palette[r % len(palette)]
                           for r in combos.groupby("split", observed=True).cumcount()]
        mode_df = mode_df.merge(combos, on=["split", "particle", "scopeid"], how="left")
        frame_col = "frame" if "frame" in mode_df.columns else "gframe_"
        speed = self._ensemble_speed_lines(mode_df, xycols, frame_col, smooth_window)
        key = str(int(split_val))
        return {
            "mode_df": mode_df,
            "frame_col": frame_col,
            "all_speed": {key: speed},
            "initial_split": int(split_val),
            "initial": mode_df,
            "init_speed": speed,
        }

    def _ensemble_view_updater(self, xycols, smooth_window, exclude_open,
                               overlay_xcols, overlay_ycols, hist_sources,
                               bin_info) -> Callable[[int], None]:
        source = self.display_source

        def update(idx: int) -> None:
            split_val = self.split_values[idx]
            prep = self._prepare_ensemble_split(split_val, xycols, smooth_window, exclude_open)
            nd = prep["mode_df"]
            data = ColumnDataSource.from_df(nd)
            source.selected.indices = []
            source.data = data
            sp = prep["init_speed"]
            self.speed_source.data = {"xs": sp["xs"], "ys": sp["ys"], "colors": sp["colors"]}
            self._update_overlays(data, overlay_xcols, overlay_ycols)
            self._update_trap(split_val)
            self._update_hists(nd, hist_sources, bin_info)
            self.split_no = idx
            self.split_slider.title = f"Split ({split_val})"
            self.fig.title.text = f"trappytv \u2014 ensemble \u2014 split {int(split_val)}"

        return update

    # ── whole view: Datashader ────────────────────────────────────────────────

    def _column(self, c: str, step: int = 1) -> np.ndarray:
        """One column of every ``step``-th kept row: from self.df, else from the loader."""
        if c in self.df.columns:
            return self.df[c].to_numpy(dtype=float)[::step]
        name = "gframe" if c == "gframe_" else c
        if step > 1:
            return self.loader.sample(step, columns=[name])[name].to_numpy(dtype=float)
        return self.loader.tracks(columns=[name])[name].to_numpy(dtype=float)

    def _plot_px(self, name: str) -> int:
        """The plot area's size in the browser, once it has been drawn."""
        try:
            return int(getattr(self.fig, name) or _RASTER_PX)
        except Exception:        # not drawn yet: Bokeh has no value for it
            return _RASTER_PX

    @staticmethod
    def _rgba(r, g, b, a) -> np.ndarray:
        """uint8 channels -> the uint32 RGBA image Bokeh's image_rgba expects."""
        a = np.asarray(a, dtype=np.uint32)
        return (np.asarray(r, np.uint32) | (np.asarray(g, np.uint32) << 8)
                | (np.asarray(b, np.uint32) << 16) | (a << 24))

    def _shade(self, x0, x1, y0, y1) -> None:
        """Draw the two notebook layers of the whole view as images of this range.

        Path:   every point joined in row order, grey, alpha 0.4, 2 px wide
                (the notebook's static "Path" line).
        Points: every ``sample``-th point, coloured by the colour column through
                the same Viridis mapper as the scatter, alpha 0.6. The latest
                point is on top, as in the scatter. 1 px each, or 3 to 5 px when
                few are in view (zoomed in), so that they stay visible.
        """
        import datashader as ds

        if not (x1 > x0):
            x0, x1 = x0 - 0.5, x0 + 0.5
        if not (y1 > y0):
            y0, y1 = y0 - 0.5, y0 + 0.5
        w, h = self._plot_px("inner_width"), self._plot_px("inner_height")
        w, h = max(min(w, 2000), 50), max(min(h, 2000), 50)
        canvas = ds.Canvas(plot_width=w, plot_height=h, x_range=(x0, x1), y_range=(y0, y1))
        self._shown = (x0, x1, y0, y1)
        frame = {"image": [], "x": [x0], "y": [y0], "dw": [x1 - x0], "dh": [y1 - y0]}

        path = self._raster_path
        if path is not None and len(path):
            hit = canvas.line(path, "x", "y", agg=ds.any()).data.astype(bool)
            wide = hit.copy()                       # 2 px wide, as line_width=2
            wide[1:, :] |= hit[:-1, :]
            wide[:, 1:] |= hit[:, :-1]
            g = np.uint8(128)                       # "gray"
            img = self._rgba(g, g, g, np.where(wide, round(255 * self._path_alpha), 0))
            self.raster_line_source.data = dict(frame, image=[img])
        else:
            self.raster_line_source.data = {k: [] for k in (*frame, "image")}

        pts = self._raster_points
        if pts is not None and len(pts):
            agg = _grow_points(canvas.points(pts, "x", "y", agg=ds.last("c")).data,
                               at_least=self._point_growth())
            mapper = self.color_mapper
            lo, hi = float(mapper.low), float(mapper.high)
            pal = np.array([int(c[1:], 16) for c in Viridis256], dtype=np.uint32)
            t = (agg - lo) / (hi - lo) if hi > lo else np.zeros_like(agg)
            idx = np.clip(np.nan_to_num(t * 256, nan=0).astype(int), 0, 255)
            rgb = pal[idx]
            img = self._rgba(rgb >> 16 & 255, rgb >> 8 & 255, rgb & 255,
                             np.where(np.isfinite(agg), round(255 * 0.6), 0))
            self.raster_points_source.data = dict(frame, image=[img])
        else:
            self.raster_points_source.data = {k: [] for k in (*frame, "image")}

        # Overlays (filtered, denoised, ...): every point and the line through
        # them, for the ones that are switched on.
        active = set(self.checkboxes.active) if self.checkboxes is not None else set()
        for i, ov in enumerate(self.raster_overlays):
            if i not in active:
                if ov["source"].data["image"]:
                    ov["source"].data = {k: [] for k in (*frame, "image")}
                continue
            if ov["frame"] is None:
                ov["frame"] = pd.DataFrame({"x": self._column(ov["x"]), "y": self._column(ov["y"]),
                                            "c": 1.0})
            line = canvas.line(ov["frame"], "x", "y", agg=ds.any()).data.astype(bool)
            dots = np.isfinite(_grow_points(
                canvas.points(ov["frame"], "x", "y", agg=ds.last("c")).data,
                at_least=self._point_growth(self.overlay_size_slider)))
            r, g, b = (int(ov["color"][k: k + 2], 16) for k in (1, 3, 5))
            alpha = np.where(dots, 255, np.where(line, 130, 0))
            ov["source"].data = dict(frame, image=[self._rgba(r, g, b, alpha)])

    def _point_growth(self, slider=None) -> int:
        """A size slider's value (px across) as px to add on each side of a point."""
        return max(0, round((float((slider or self.size_slider).value) - 1) / 2))

    def _reshade(self) -> None:
        self._shade(*self._shown)

    def _raster_from_selects(self, reset_range: bool = True) -> None:
        """Read the columns the images need (X, Y, colour), then draw them."""
        xc, yc = self.x_select.value, self.y_select.value
        x, y = self._column(xc), self._column(yc)
        self._raster_path = pd.DataFrame({"x": x, "y": y})   # NaN breaks the line, as Bokeh
        step = self._raster_step
        cc = self._raster_color_col
        c = self._column(cc, step) if cc in self.columns else np.full(len(x[::step]), np.nan)
        pts = pd.DataFrame({"x": x[::step], "y": y[::step], "c": c[: len(x[::step])]})
        self._raster_points = pts[np.isfinite(pts["x"]) & np.isfinite(pts["y"])]
        ok = np.isfinite(x) & np.isfinite(y)
        if reset_range and ok.any():
            self._raster_range = (float(x[ok].min()), float(x[ok].max()),
                                  float(y[ok].min()), float(y[ok].max()))
        self._shade(*(self._zoom or self._raster_range))

    def _hide_sample(self, frame_col: str) -> None:
        """All points are in the image: the browser's sample only shows when selected."""
        glyph = self.scatter.glyph
        self.scatter.selection_glyph = glyph.clone(
            size=5, fill_color="#ff6a00", fill_alpha=0.6, line_alpha=0.0)
        # The legend's "Points" entry needs a visible marker: one NaN row.
        mark = self.fig.scatter(
            "x", "y", source=ColumnDataSource({"x": [np.nan], "y": [np.nan]}),
            size=5, color=Viridis256[64], alpha=0.6)
        self.legend_mark = mark
        for legend in self.fig.legend:
            for item in legend.items:
                if self.scatter in item.renderers:
                    item.renderers = [mark]
        glyph.update(size=5, fill_alpha=0.0, line_alpha=0.0)
        # These set the size and the opacity of the sample; the images follow
        # the sliders instead (see _view_all_server).
        for slider in (self.size_slider, self.alpha_slider):
            cbs = slider.js_property_callbacks.get("change:value", [])
            slider.js_property_callbacks["change:value"] = [
                cb for cb in cbs if self.scatter not in cb.args.values()]

    # ── whole view: every point interactive (optional) ────────────────────────

    def _dense_xy(self) -> dict:
        return {"x_": self._column(self.x_select.value).astype(np.float32),
                "y_": self._column(self.y_select.value).astype(np.float32)}

    def set_all_points_interactive(self, on: bool) -> int:
        """Whole view: hover and select on every point instead of on the sample.

        Sends all points to the browser (about 20 bytes each: position and the
        hover columns) as an invisible layer over the Datashader image. The side
        panels and the histograms keep following the sample. Returns the number
        of points sent.
        """
        if self.dense_renderer is not None:
            if self.dense_renderer in self.fig.renderers:
                self.fig.renderers.remove(self.dense_renderer)
            self.dense_renderer = self.dense_source = None
            self._apply_hover()
        if not on or self._on_ranges is None:        # None: not in the whole view
            return 0

        data, tips = self._dense_xy(), []
        for c in ("gframe_", "split", "frame", "particle"):
            if c not in self.columns and c not in self.df.columns:
                continue
            v = self._column(c)
            ints = np.isfinite(v).all() and (v == np.round(v)).all() and np.abs(v).max() < 2**31
            small = ints and v.min() >= 0 and v.max() < 2**16
            data[c] = v.astype(np.uint16 if small else np.int32 if ints else np.float32)
            tips.append((c, f"@{c}"))
        tips.insert(1, ("(X, Y)", "(@x_, @y_)"))
        self.dense_source = ColumnDataSource(data)
        self.dense_renderer = self.fig.scatter(
            "x_", "y_", source=self.dense_source, size=5, alpha=0.0, line_color=None,
            selection_color="#ff6a00", selection_alpha=0.6, nonselection_alpha=0.0,
        )
        self.hover.update(renderers=[self.dense_renderer], tooltips=tips, formatters={}, limit=3)
        return len(data["x_"])

    def _on_xy_change(self) -> None:
        self._raster_from_selects()
        if self.dense_source is not None:
            self.dense_source.data = {**self.dense_source.data, **self._dense_xy()}

    def _on_color_change(self, col: str) -> None:
        """Colour select changed: recolour the points image like the scatter."""
        if col not in self.columns:
            return
        c = self._column(col, self._raster_step)
        fin = c[np.isfinite(c)]
        if len(fin):
            # the JS colour callback sets the mapper from the interactive sample;
            # the image uses the range of the points it draws
            self.color_mapper.low, self.color_mapper.high = float(fin.min()), float(fin.max())
        self._raster_color_col = col
        self._raster_from_selects(reset_range=False)

    def _side_background(self, frame_col: str, bins: int = 2000) -> pd.DataFrame:
        """The notebook's grey background line of each side panel, decimated.

        For each of ``bins`` frame bins, the line passes through the minimum and
        the maximum of the column there, which draws the same band as the line
        through every point at screen resolution.
        """
        cols = list(dict.fromkeys(
            [sel.value for sel in self.side_selects if sel.value in self.columns]
            + [c for c, _ in self.side_cols if c in self.columns]))
        key = (frame_col, tuple(cols), bins)
        cached = getattr(self, "_bg_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        f = self._column(frame_col)
        out = {}
        ok = np.isfinite(f)
        if not ok.any():
            return pd.DataFrame({frame_col: []})
        lo, hi = float(f[ok].min()), float(f[ok].max())
        edges = np.linspace(lo, hi, bins + 1)
        b = np.clip(np.searchsorted(edges, f[ok], side="right") - 1, 0, bins - 1)
        centers = (edges[:-1] + edges[1:]) / 2
        out[frame_col] = np.repeat(centers, 2)
        for c in cols:
            if c == frame_col:
                continue
            v = self._column(c)[ok]
            mn = np.full(bins, np.inf)
            mx = np.full(bins, -np.inf)
            fin = np.isfinite(v)
            np.minimum.at(mn, b[fin], v[fin])
            np.maximum.at(mx, b[fin], v[fin])
            mn[~np.isfinite(mn)] = np.nan
            mx[~np.isfinite(mx)] = np.nan
            out[c] = np.column_stack([mn, mx]).ravel()
        bg = pd.DataFrame(out)
        self._bg_cache = (key, bg)
        return bg

    def _view_all_server(self, sample, xycols, line_alpha, line_color, hover_columns,
                         interactive_points: int = 20_000) -> None:
        """view_all in server mode: looks like the notebook's, sends a fraction of it.

        As in the notebook: a grey path through every point, every ``sample``-th
        point coloured by frame, side panels with a grey background line of all
        data, histograms of every ``sample``-th point. Those are drawn on the
        server (images and a decimated line). Only about ``interactive_points``
        rows go to the browser, for hover, selection and the column selects.
        """
        xycols = list(xycols or self.default_xycols)
        frame_col = "gframe_"
        sample = max(int(sample), 1)

        self._clear_renderers()
        step = max(sample, auto_sample(len(self.df), interactive_points))
        sampled_df = self.loader.sample(step).rename(columns={"gframe": "gframe_"})
        self.source = ColumnDataSource(sampled_df)

        # The notebook's layers of all data, as server-rendered images.
        empty = {"image": [], "x": [], "y": [], "dw": [], "dh": []}
        self.raster_line_source = ColumnDataSource(dict(empty))
        self.raster_points_source = ColumnDataSource(dict(empty))
        self.raster_line_renderer = self.fig.image_rgba(
            image="image", x="x", y="y", dw="dw", dh="dh",
            source=self.raster_line_source, level="underlay",
        )
        self.raster_points_renderer = self.fig.image_rgba(
            image="image", x="x", y="y", dw="dw", dh="dh",
            source=self.raster_points_source, level="glyph",
        )
        self._raster_path = self._raster_points = None
        self._raster_step = sample
        self._raster_color_col = frame_col
        self._path_alpha = line_alpha

        # Mapper over every point's frame, as the notebook (self.df[frame_col]).
        color = transform(frame_col, self._make_color_mapper(frame_col))
        # The visible path is the image. The line itself draws one NaN row with
        # the same column names: nothing shows in the plot, the X/Y selects keep
        # their usual target, and the legend's "Path" entry (drawn from the
        # source's first row) shows the notebook's grey line.
        path_source = ColumnDataSource({k: [np.nan] for k in self.source.data})
        self._render_glyphs(
            xycols,
            line_source=path_source,
            scatter_source=self.source,
            scatter_color=color,
            line_alpha=line_alpha,
            line_color=line_color,
        )
        self.frame_col = frame_col
        self._render_sides(self.source, frame_col=frame_col,
                           background_df=self._side_background(frame_col))
        # The overlay glyphs draw one NaN row (legend and controls only); the
        # overlays themselves are images of every point.
        valid = self._render_filtered_overlays(
            pd.DataFrame({c: [np.nan] for c in self.columns}))
        for (_, xc, yc), (line, _) in zip(valid, self.overlay_renderers):
            src = ColumnDataSource(dict(empty))
            self.raster_overlays.append({
                "x": xc, "y": yc, "color": line.glyph.line_color, "frame": None, "source": src,
                "renderer": self.fig.image_rgba(image="image", x="x", y="y", dw="dw", dh="dh",
                                                source=src, level="glyph")})
        bin_info = self._compute_hist_bin_info()
        hist_sources = self._render_hists(bin_info, sampled_df)
        # Initial histograms from every sample-th row, as the notebook.
        hist_cols = {c for sp in self._hist_specs for k, c in sp.items()
                     if k in ("col", "xraw", "yraw", "xfilt", "yfilt")}
        if hist_cols and hist_cols <= set(self.df.columns):
            self._update_hists(self.df[list(hist_cols)].iloc[::sample], hist_sources, bin_info)
        self._add_trap(self.split_values[0] if self.split_values else None)
        self._add_fov()

        self._finalize(
            title=(f"trappytv :: {self.scopeid} :: full view "
                   f"({'all points' if sample == 1 else f'every {sample}th point'})"),
            hover_columns=hover_columns,
            disable_split_slider=True,
            wire_checkboxes=True,
        )
        # Raw line / Raw scatter also show or hide the images (added after
        # _finalize, which resets the raw-checkbox callbacks).
        self.raw_checkboxes.js_on_change("active", CustomJS(
            args=dict(line=self.raster_line_renderer, pts=self.raster_points_renderer),
            code="line.visible = cb_obj.active.includes(0); pts.visible = cb_obj.active.includes(1);",
        ))
        # Opacity sliders of the images. Their pixels already carry an alpha.
        self.alpha_slider.js_on_change("value", CustomJS(
            args=dict(glyph=self.raster_points_renderer.glyph),
            code="glyph.global_alpha = Math.min(1, cb_obj.value / 0.6);",
        ))
        if self.raster_overlays:
            # The glyphs only hold a NaN row here: the sliders drive the images.
            for slider in (self.overlay_size_slider, self.overlay_alpha_slider):
                slider.js_property_callbacks.pop("change:value", None)
            glyphs = [o["renderer"].glyph for o in self.raster_overlays]
            for g in glyphs:
                g.global_alpha = min(1.0, float(self.overlay_alpha_slider.value) + 0.3)
            self.overlay_alpha_slider.js_on_change("value", CustomJS(
                args=dict(glyphs=glyphs),
                code="for (const g of glyphs) g.global_alpha = Math.min(1, cb_obj.value + 0.3);",
            ))
        if sample == 1:
            self._hide_sample(frame_col)

        self._raster_from_selects()
        self._on_ranges = lambda e: self._shade(e.x0, e.x1, e.y0, e.y1)
        self._on_xy = self._on_xy_change
        self._on_overlays = self._on_size = self._reshade
        self._on_color = self._on_color_change


def auto_sample(rows: int, target: int = 20_000) -> int:
    """The ``sample`` step that sends about ``target`` points to the browser."""
    return max(1, math.ceil(rows / max(target, 1)))
