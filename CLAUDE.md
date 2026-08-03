# trappytv

Interactive Bokeh visualization widget for Trappy-Scopes microscopy trajectory data. Runs inside Jupyter notebooks; not a web app, not a standalone server.

## Stack

Pure Python (≥3.10), Bokeh ≥3.0, pandas, numpy, h5py. No `setup.py`/`pyproject.toml` — the package is not pip-installable; notebooks use it via `git clone` + adding the repo root to `sys.path` (or running from the repo root). No test suite exists anywhere in the repo.

## Layout

```
trappytv/
  __init__.py      exports CellView, TrappyTV
  cellview.py       CellView: reads the HDF5 "cell set" file, computes speed
  trappycore.py     TrappyCore: figures, widgets, layout, shared renderer helpers (no view logic)
  trappytv.py       TrappyTV(TrappyCore): hover system, overlays, the 3 view modes, histograms
  extraplots.py     subpix_hist / residual_hist — legacy helpers, superseded by the histogram
                     pipeline in trappytv.py, kept for backward compat
analysis/           outliers.py, sg.py — standalone analysis scripts, not imported by trappytv/
examples/           demo notebooks (example.ipynb, example_ensamble_mode.ipynb)
docs/               mkdocs site (mkdocs.yml at repo root)
```

## Data model (`CellView`)

Reads an HDF5 "cell set" per the Trappy-Scopes Cell Atlas spec. Auto-detects single-cell vs. ensemble mode from whether the `metadata` HDF node is a group with no top-level attrs (`_detect_ensemble`). This single boolean (`self.ensemble`) then determines whether `fov`, `xyr`, and `metadata` are plain values or `dict[eid, ...]`.

Exposes: `cell.dfs["tracks"]` (trajectory df, already filtered to drop `failed_split` rows), `cell.dfs["xyr"]` (trap-centre trajectory), `cell.fov`, `cell.metadata`, `cell.counts`.

`add_columns`/`filter`/`keep_columns` mutate `cell.dfs["tracks"]` in place — there's no undo; if you need to try several filters, keep a copy of the original `CellView` object or reload.

## Widget model (`TrappyCore` → `TrappyTV`)

`TrappyCore.__init__` builds everything eagerly: figures → widgets → layout, in that order, before any view method is called. `self.df` is loaded once in `_load_cell` and never mutated afterward — view methods build separate `ColumnDataSource`s from it.

Every `TrappyTV.view_*` method follows the same 11-step sequence (documented in detail in `trappytv.py`'s module docstring and inline comments):
`_clear_renderers` → set `self.source`/`self.full_source` → `_make_color_mapper` → `_render_glyphs` → `_render_sides` → `_render_filtered_overlays` → `_precompute_split_hists`/`_render_hists` → `_add_fov` → set `self.frame_col` → build split-slider `CustomJS` → `_finalize(...)`.

Almost all interactivity (split slider, checkboxes, sliders, dropdowns) is wired as Bokeh `CustomJS` — no Python round-trip once the notebook cell has rendered. This is why the widget is fast, but it also means: **most bugs in this codebase are JS bugs embedded in Python f-strings/`code="""..."""` blocks**, not Python bugs. When debugging, check what fields the `CustomJS` `args=dict(...)` actually pass vs. what the JS `code` references by name — mismatches fail silently in the browser console, not in Python.

Three view modes, each disables/repurposes different controls: `view_split` (one split, live overlays), `view_all` (full trajectory, sampled scatter, split slider disabled), `view_ensemble` (multi-particle, per-split speed panel, requires `scopeid`+`particle` columns).

## Known bugs (carried over from README + confirmed by reading the code)

- `_render_sides` (trappytv.py): the background-line guard only checks `frame_col in background_df.columns`, not `y_col` — will raise `KeyError`/crash if `y_col` is missing from `background_df`.
- `_wire_xy_selects` (trappycore.py): passes the whole `fig` object into the `CustomJS` and indexes `fig.xaxis[0]`/`fig.yaxis[0]` inside JS, unlike `_wire_side_selects` which passes a direct axis reference. This pattern is documented elsewhere as unreliable — should be changed to pass `xaxis=fig.xaxis[0], yaxis=fig.yaxis[0]` directly.
- `_prepare_ensemble` (trappytv.py): hard-requires a `scopeid` column. Passing single-cell data into `view_ensemble` raises `KeyError` with no guard or user-facing error message.
- `CellView.__init__`: `self.first_frames` is only ever set when `datapath` is a directory (not a `.hd5`/`.h5` file) *and* `first_frames.npy` exists at that path. Any code that reads `cell.first_frames` unconditionally will hit an `AttributeError` for the (common) single-file case.
- `CellView.__call__`: assumes a `postprocess` column exists when `reliable=True` (`df.postprocess.isin(...)`) and an `ep_unrefined` column when `high_ep_filter=True` — no existence checks, unlike the rest of the class which guards column presence carefully.
- No packaging metadata (`setup.py`/`pyproject.toml`) — anyone trying `pip install trappytv` or using it outside a notebook cloned next to their working directory will fail silently or need manual `sys.path` hacking.
- No automated tests. All verification is manual (open a notebook, visually check the widget). Any refactor of the `CustomJS` blocks in particular has no safety net.

## Conventions worth knowing before editing

- Layout height constants (`_H_ROW_SELECT`, `_H_ROW_SLIDER`, etc. in `trappycore.py`) are load-bearing for the two-column layout staying vertically aligned — if you add/remove a widget row, update `_controls_h` and these constants together, not just one side.
- `_wire_*` methods always pop the existing JS callback (`js_property_callbacks.pop(...)`) before adding a new one — this pattern must be followed for any new interactive widget, or callbacks stack across repeated view-mode switches in the same notebook session.
- Overlay sliders (`overlay_size_slider`/`overlay_alpha_slider`) are intentionally non-interactive at the checkbox level but wired at `_finalize` time — read the comment in `_wire_overlay_sliders` before assuming all sliders behave the same way; some are deliberately kept non-JS-reactive for performance (see `_build_overlay_sliders` docstring).
- `trap_source`/`xyr_source` normalize the resolved radius column name to the literal key `"radius"` so glyphs/JS never need to know whether the underlying column was `rout`, `reff`, or `r`. Don't reintroduce the raw column name into JS-facing code.
