"""
trappytv-server: the trappytv page (runs once per browser session).

AI-written (Claude, 2026-12-21).

Pick an atlas -> it is exported to Parquet in the cache (once; trappytv.cellset)
-> the TrappyTV widget opens in server mode, with three views:

- Split:    one split at a time; the split slider reloads it on the server.
- Whole:    every point, drawn by Datashader and re-rendered on zoom, with a
            sample of the points interactive.
- Ensemble: every particle of a split, coloured, with speed lines.

The table the views share across splits is held once per server process
(infra.served_cell); each session only holds the split it shows.
"""

import os
import asyncio
import time

import panel as pn
from bokeh.models import InlineStyleSheet

from infra import ATLAS_ROOT, list_atlases, peak_rss_mib, server_busy, served_cell
from trappytv import TrappyTV

pn.extension()

PAGE_FIT_CSS = ":host { max-width: calc(100vh - 330px); }"   # 210 px controls + page header
WHOLE_VIEW_POINTS = 20_000    # rows sent to the browser in the whole view (hover, selection)

atlases = list_atlases()
picker = pn.widgets.Select(
    name=f"Atlas ({len(atlases)} under {ATLAS_ROOT})", options=[""] + atlases, width=360,
)
open_btn = pn.widgets.Button(name="Open", button_type="primary", align="end")
view = pn.widgets.RadioButtonGroup(
    options=["Split", "Whole", "Ensemble"], value="Split", disabled=True, align="end",
)
all_points = pn.widgets.Checkbox(name="Hover on all points", value=True, visible=False, align="end")
status = pn.pane.Markdown("Pick an atlas and press **Open**.", sizing_mode="stretch_width")
plot_area = pn.Column(sizing_mode="stretch_width")
state = {"tv": None, "rel": None}


def _mem():
    peak = peak_rss_mib()
    return f" Server peak memory {peak:.0f} MiB." if peak else ""


def show_view(name):
    tv = state["tv"]
    t0 = time.time()
    with tv.batched():
        if name == "Split":
            tv.view_split(split_no=tv.split_no if tv.split_no < len(tv.split_values) else 0)
        elif name == "Whole":
            tv.view_all(sample=1, interactive_points=WHOLE_VIEW_POINTS)   # 1: draw all points
        else:
            tv.view_ensemble(xycols=("x", "y") if "x" in tv.columns else tv.default_xycols)
    all_points.visible = name == "Whole"
    return time.time() - t0


def on_all_points(*_):
    """Hover and select on every point (sent to the browser) or on the sample."""
    if state["tv"] is None or view.value != "Whole":
        return
    try:
        with state["tv"].batched():
            n = state["tv"].set_all_points_interactive(all_points.value)
        status.object = (f"`{state['rel']}`: " + (
            f"sending all {n:,} points; hover works on every point once they arrive." if n
            else f"hover works on a sample of about {WHOLE_VIEW_POINTS:,} points.") + _mem())
    except Exception as exc:
        status.object = f"**Could not switch the points:** {exc}"


def on_view(event):
    if state["tv"] is None or view.disabled:
        return
    try:
        dt = show_view(event.new)
        status.object = f"`{state['rel']}`: {event.new.lower()} view in {dt:.1f} s.{_mem()}"
        if event.new == "Whole" and all_points.value:
            # Afterwards, so that the plot shows before ~20 MB of points arrive.
            pn.state.curdoc.add_timeout_callback(on_all_points, 500)
    except Exception as exc:   # show the reason, keep the session
        status.object = f"**Could not show the {event.new.lower()} view:** {exc}"


async def on_open(_):
    rel = picker.value
    if not rel:
        status.object = "Pick an atlas first."
        return
    if server_busy():
        status.object = "**Server busy** (memory nearly full). Try again in a few minutes."
        return
    open_btn.disabled = True
    view.disabled = True
    status.object = f"Preparing `{rel}` … (the first time, an atlas is converted; about 30 s)"
    t0 = time.time()
    try:
        cell, converted = await asyncio.to_thread(served_cell, rel)
        t_data = time.time() - t0
        tv = TrappyTV(cell)
        # The notebook sizes the square figure to fit the window under the
        # widget's own controls; here the page header sits above them too.
        left = tv.layout.children[0]
        left.stylesheets = list(left.stylesheets) + [InlineStyleSheet(css=PAGE_FIT_CSS)]
        state.update(tv=tv, rel=rel)
        view.value = "Split"
        show_view("Split")
        plot_area.objects = [pn.pane.Bokeh(tv.layout, sizing_mode="stretch_width")]
        how = "converted" if converted else "from the cache"
        status.object = (
            f"`{rel}`: {len(tv.df):,} points in {len(tv.split_values)} splits, "
            f"{how} in {t_data:.1f} s; first view after {time.time() - t0:.1f} s.{_mem()}"
        )
        view.disabled = False
    except Exception as exc:  # show the reason to the user, keep the server alive
        status.object = f"**Could not open** `{rel}`: {exc}"
    finally:
        open_btn.disabled = False


open_btn.on_click(on_open)
view.param.watch(on_view, "value")
all_points.param.watch(on_all_points, "value")

pn.Column(
    pn.Row(
        pn.pane.Markdown("## trappytv", margin=(0, 20, 0, 10)),
        picker, open_btn, view, all_points,
        *([] if os.environ.get("LOGIN") == "off" else [pn.pane.HTML('<a href="/logout">Log out</a>', align="end")]),
    ),
    status,
    plot_area,
    sizing_mode="stretch_width",
).servable(title="trappytv")
