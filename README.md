# trappytv

Interactive Bokeh visualisation for [Trappy-Scopes](https://trappy-scopes.github.io) trajectory data. Runs inside Jupyter notebooks.

<img src="https://github.com/Trappy-Scopes/trappytv/blob/main/docs/assets/trappytv_logo.png?raw=true">

---

A live demo can be found at: [www.trappy-scopes.github.io/trappytv](https://trappy-scopes.github.io/trappytv).

```python
from trappytv import CellView, TrappyTV

cell = CellView("path/to/data.hd5")
tv   = TrappyTV(cell)
tv.view_split()
```

---

## Installation

```bash
git clone https://github.com/Trappy-Scopes/trappytv.git
```

Requires Python ≥ 3.10, Bokeh ≥ 3.0.

---

## Loading data — `CellView`

`CellView` reads an HDF5 file produced by the Trappy-Scopes postprocessing pipeline. It exposes `cell.dfs["tracks"]` (the trajectory DataFrame) and optionally `cell.fov` (first-frame image), `cell.metadata`, `cell.dfs["xyr"]` (trap-centre trajectory), and `cell.counts`.

```python
cell = CellView(
    "path/to/data.hd5",           # or a postprocess/ directory
    xycols=("x_unrefined", "y_unrefined"),  # columns used for speed computation
    compute_speed=True,            # adds a "speed" column via np.gradient per particle
    verbose=True,                  # print loading stages to stdout
    protected_cols=None,           # extra columns kept by keep_columns()
)
```

Single-cell vs. ensemble is auto-detected from the HDF5 `metadata` node. In ensemble mode `cell.fov` is a `dict[eid, np.ndarray]`; in single-cell mode it is a plain `np.ndarray`.

### Useful methods before visualising

```python
cell.add_columns(inputs, func, outputs)   # derive new columns; func receives the full df
cell.filter(func)                          # row-wise boolean filter: func(df) -> bool Series
cell.keep_columns(cols)                   # drop unused columns (protected cols always kept)
```

`add_columns` behaviour: `inplace=True` (default) means `func` returns a complete replacement DataFrame; `inplace=False` means `func` returns only the new columns, which are merged in by index.

---

## Constructing `TrappyTV`

```python
tv = TrappyTV(
    cell,
    width=None, height=None,           # optional max size of the main figure (px)
    default_xycols=("x_unrefined", "y_unrefined"),
    filtered_columns={                  # overlay trajectories (all view modes)
        "filtered":     ["xf",       "yf"     ],
        "denoised":     ["xf_11Hz",  "yf_11Hz"],
        "anti-aliased": ["xf_3Hz",   "yf_3Hz" ],
    },
    side_cols=[                         # side panels shown to the right
        ("speed",  "Speed"),
        ("signal", "Signal"),
        ("temp",   "Temp"),
    ],
    hover_builder=None,                 # callable(columns) -> list[(label, spec)]
    hover_columns=["split", "frame", "particle"],
    compute_hists=True,                 # set False to skip histogram row entirely
)
```

The layout is responsive. The main figure is square and as large as fits the browser window (its width is capped at the window height minus the controls). `width` and `height` are optional upper bounds; pass them to keep the widget smaller. The right column takes the remaining width and the same height as the left column, so the side panels share that height. On narrow screens the right column wraps below the left one. When `compute_hists=False` the histogram row is omitted from the layout and no per-split histogram data is pre-computed, which speeds up the initial render significantly for large datasets.

---

## Layout

The widget is a two-column layout:

**Left column** — logo · X/Y/Color dropdowns · Alpha/Size/Split sliders · Raw-glyph checkboxes · Trap/FOV checkboxes + (ensemble) FOV scope selector · (if `filtered_columns`) overlay checkboxes + size/alpha sliders · main trajectory figure.

**Right column** — text info div · (if `compute_hists=True`) histogram row · per-panel [dropdown + size/alpha sliders + figure] repeated for each side panel.

### Histogram row

One histogram figure per column in `hist_cols` (defaults to the first 5 numeric columns). Global bin edges are computed once from the full dataframe; per-split counts are pre-computed in Python, serialised into the split-slider JS callback, and swapped in without any Python round-trip. This makes the slider fast even with many splits. Pass `compute_hists=False` to skip the row entirely.

### FOV image (ensemble mode)

In ensemble mode each scope has its own FOV. A dropdown next to the "FOV image" checkbox lets you pick which scope's image to overlay. The dropdown is populated from the eid keys in `cell.fov` and is only visible when a dict FOV is loaded.

---

## View modes

### `view_split`

```python
tv.view_split(
    split_no=0,           # index into split_values for the initial split
    xycols=None,          # overrides default_xycols
    line_alpha=0.4,
    line_color="gray",
    hover_columns=None,
)
```

Renders one split at a time. The split slider switches between splits live (pure JS). A `full_source` holding all splits is serialised once; the slider filters it client-side and rewrites the display source and all overlay sources.

Filtered-column overlays are drawn as static non-interactive line + scatter glyphs. The checkboxes toggle their visibility. Overlay size and alpha are wired interactively via the overlay sliders.

---

### `view_all`

```python
tv.view_all(
    sample=10,            # scatter shows every Nth row; lower = slower
    xycols=None,
    line_alpha=0.4,
    line_color="gray",
    hover_columns=None,
)
```

Renders the full trajectory across all splits. A static grey line spans every point; the interactive scatter shows every `sample`-th row. The split slider is disabled. Filtered-column overlays are drawn from the sampled df and are static (no per-split update). Histograms are computed from the full dataframe.

---

### `view_ensemble`

```python
tv.view_ensemble(
    xycols=("x", "y"),
    smooth_window=25,      # rolling average window for per-particle speed
    exclude_open=False,    # if True, drops rows where trap_open == True
    hover_columns=None,
)
```

Renders all particles across an ensemble. Each `(particle, scopeid)` pair gets a unique colour per split. The split slider switches the ensemble live and updates the main scatter, overlay sources, speed panel, and histograms. The first side panel shows a rolling-averaged speed trace per particle (`multi_line`). Filtered-column overlays are active and update with the split slider. Requires `scopeid` and `particle` columns in the dataframe.

---

## Controls (all modes)

| Control | What it does |
|---|---|
| X / Y dropdowns | Change the main figure axes |
| Color dropdown | Change the colormap source column |
| Alpha / Size sliders | Main scatter appearance |
| Raw line / Raw scatter | Toggle visibility of the primary glyphs |
| Trap boundary / FOV image | Toggle trap-circle and FOV image overlays |
| FOV scope selector | (Ensemble only) Pick which scope's FOV image to show |
| Split slider | Switch split (live JS in `view_split` and `view_ensemble`) |
| Panel dropdowns | Change the y-column shown in each side panel |
| Panel Size / Alpha | Per-panel scatter appearance (live JS) |
| Overlay checkboxes | Toggle filtered-column overlay visibility (all modes) |
| Overlay Size / Alpha | Overlay glyph appearance (live JS) |

---

## Hover and text info

```python
tv.set_hover_columns(["split", "frame", "particle"])  # replace hover columns live
tv.set_hover_builder(my_fn)                            # replace the tooltip builder
tv.update_text_info("<b>my label</b> | split 3 | 1200 pts")  # update the info div
```

The default hover builder auto-selects `gframe_`, `split`, `x/y`, `frame`, `particle`, `scopeid`, and `dt` (formatted as datetime).

---

## For developers

The codebase is split into two files:

- **`trappycore.py`** — `TrappyCore`: data loading, figure/widget creation, layout assembly, shared renderer helpers. No view logic.
- **`trappytv.py`** — `TrappyTV(TrappyCore)`: hover system, overlay rendering, three view modes, histogram computation.
- **`cellview.py`** — `CellView`: HDF5 reader, speed computation, column helpers.
- **`extraplots.py`** — `subpix_hist`, `residual_hist`: histogram helper functions (used internally; now superseded by the generalised histogram pipeline).

### TrappyCore responsibilities

**Data** — `_load_cell` runs once, renames `gframe → gframe_`, resolves `split_values`. `self.df` is never mutated after this.

**Figures** — `_build_figures` creates `self.fig` (main), `self.hist_figs` (one per `_hist_cols`, empty list when `compute_hists=False`), and `self.side_figs`. Placeholder invisible renderers (`self.scatter`, `self.line`) are created so wiring methods always have valid targets.

**Widgets** — each widget group has a `_build_*` method. Build methods only create widget objects — no callbacks. `_build_fov_select` creates the ensemble FOV dropdown (disabled/invisible until `_add_fov` populates it).

**Wiring** — each `_wire_*` method attaches JS callbacks to the *current* renderers. All wiring clears existing callbacks before adding new ones to prevent stacking across repeated view calls. All wiring runs inside `_finalize`, called at the end of every view method.

**Layout** — `_build_layout` assembles the two-column layout with Bokeh `sizing_mode`s instead of pixel sizes: widgets and histograms stretch to the column width, the main figure scales with its width at a 1:1 aspect ratio, and the side panels stretch to fill the right column's height. Two small CSS rules make the columns wrap on narrow screens and keep the main figure within the window height. The histogram row is only included when `self.hist_figs` is non-empty. The FOV scope selector (`fov_select`) sits in the same row as `trap_fov_checkboxes`.

**Layout constants** (in `trappycore.py`):

```python
_H_HIST         = 140  # histogram row height (omitted when compute_hists=False)
_MIN_COL_WIDTH  = 420  # below this a column wraps under the other one
_MIN_SIDE_H     = 120  # smallest height of a side panel
```

### TrappyTV view construction

Every view method follows the same sequence:

1. `_clear_renderers()` — removes `self.scatter`, `self.line`, and all overlay renderers; wipes the legend
2. Set `self.source` (and `self.full_source` if a split slider JS callback is needed)
3. `_make_color_mapper(frame_col)` — creates a `LinearColorMapper` (not called in `view_ensemble`)
4. `_render_glyphs(...)` — draws the main line + scatter; sets `self.line` and `self.scatter`
5. `_render_sides(...)` — populates `self.other_scatters`
6. `_render_filtered_overlays(split_df)` — draws filtered-column overlays; populates `self.overlay_sources`
7. `_precompute_split_hists()` + `_render_hists(...)` — builds and displays histogram row (no-op when `compute_hists=False`)
8. `_add_fov()` — idempotent; adds FOV image renderer(s) to `self.fig`
9. Set `self.frame_col` (used by `_wire_side_selects`)
10. Build a `CustomJS` split callback if needed (must include `overlay_sources`, `split_values`)
11. `_finalize(wire_checkboxes=True, ...)` — wires all callbacks and calls `display()`

### Adding a new view mode

1. Add `view_<name>(self, ...)` following the sequence above.
2. Always pass `wire_checkboxes=True` to `_finalize` so overlay checkboxes are active.
3. The split slider is always present; pass `split_callback=None` to leave it inert, or `disable_split_slider=True` to disable it.
4. When building a split-slider JS callback, always pass `split_values=self.split_values` and convert the slider position to a split value with `const split_val = split_values[Math.round(cb_obj.value)]`.
5. Include `overlay_sources`, `overlay_xcols`, `overlay_ycols` in the callback args and update them on each slider change.

### Histogram pipeline

`_precompute_split_hists()` computes global bin edges from the full dataframe once (per column in `_hist_cols`), then counts per split using those fixed edges. This is much faster than recomputing edges per split. Data format: `{split_key: [{left, right, top}, ...]}`. `_render_hists()` creates one `ColumnDataSource` per figure and renders `quad` glyphs; the split callback swaps `source.data` client-side.

### FOV controls

`_add_fov()` is idempotent and handles both single-cell (one renderer → `self.fov_renderer`) and ensemble (one renderer per eid → `self._fov_renderers_dict`) modes. The "FOV image" checkbox and the `fov_select` dropdown are cross-wired in JS: the checkbox reads `fov_select.value` to decide which renderer to show/hide; the dropdown reads the checkbox state to decide whether to make the newly selected renderer visible.

### Hover system

`hover_builder(columns)` is a callable stored on the instance. Override with `set_hover_builder(fn)` or pass `hover_builder=` at construction. `_apply_hover` updates the existing `HoverTool` in place so it always points at the current `self.scatter`.

### Side panel column selector

`_wire_side_selects` passes `yaxis=fig.yaxis[0]` as a direct CustomJS arg (not `fig`) so that `yaxis.axis_label = col` is a reliable direct model update.

### Known bugs

- `_render_sides` background line will crash if `y_col` is missing from `background_df` — the guard only checks `frame_col`, not `y_col`
- `_wire_xy_selects` passes the whole `fig` object to JS and indexes `fig.xaxis[0]` — axis label updates may be unreliable; use direct axis references as `_wire_side_selects` does
- `_prepare_ensemble` requires a `scopeid` column; single-cell data passed to `view_ensemble` will raise `KeyError`
