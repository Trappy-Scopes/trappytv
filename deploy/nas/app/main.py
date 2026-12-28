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

from infra import ATLAS_ROOT, CACHE_ROOT, list_atlases, peak_rss_mib, server_busy, served_cell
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
try:                                   # written by auto_update.sh: the deployed commit
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")) as f:
        version = f" (version `{f.read().strip()}`)"
except OSError:
    version = ""
status = pn.pane.Markdown(f"Pick an atlas and press **Open**.{version}", sizing_mode="stretch_width")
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


# ── Update button ─────────────────────────────────────────────────────────────
# The container cannot update itself. The button leaves a request in the cache
# folder; auto_update.sh on the NAS picks it up and writes its progress there.
UPDATE_REQUEST, UPDATE_STATUS = CACHE_ROOT / "update-request", CACHE_ROOT / "update-status"
update_btn = pn.widgets.Button(name="Update", align="end", visible=UPDATE_STATUS.exists())
update_note = pn.pane.Markdown("", sizing_mode="stretch_width", visible=False)
update = {"asked": 0.0, "poll": None}


def update_status():
    """(time, busy, text) as the updater last wrote it."""
    try:
        t, kind, text = UPDATE_STATUS.read_text().strip().split(" ", 2)
        return int(t), kind == "busy", text
    except (OSError, ValueError):
        return 0, False, ""


def poll_update():
    t, busy, text = update_status()
    waited = time.time() - update["asked"]
    if t < int(update["asked"]):                       # not picked up yet
        if waited < 180:
            return
        busy, text = False, "The updater on the NAS is not answering"
        UPDATE_REQUEST.unlink(missing_ok=True)
    update_note.object = f"**Update:** {text}{' …' if busy else '.'}"
    if not busy:
        update["poll"].stop()
        update_btn.disabled = False


def on_update(_):
    update_btn.disabled = True
    update_note.visible = True
    update["asked"] = time.time()
    try:
        UPDATE_REQUEST.touch()
    except OSError as exc:
        update_note.object = f"**Update:** could not ask for it: {exc}"
        update_btn.disabled = False
        return
    update_note.object = "**Update:** asked; it starts within a minute. The page reloads by itself if there is a new version."
    update["poll"] = pn.state.add_periodic_callback(poll_update, period=2000)


update_btn.on_click(on_update)
# The new version starts in a new container, which ends this session: once the
# server has been away and is back, reload.
update_btn.js_on_click(code="""
if (window.ttvWatch) clearInterval(window.ttvWatch);
let away = false; const until = Date.now() + 20 * 60 * 1000;
window.ttvWatch = setInterval(async () => {
  if (Date.now() > until) { clearInterval(window.ttvWatch); return; }
  let up = false;
  try { up = (await fetch('liveness', {cache: 'no-store', signal: AbortSignal.timeout(4000)})).ok; } catch (e) {}
  if (!up) away = true; else if (away) { clearInterval(window.ttvWatch); window.location.reload(); }
}, 1000);
""")

open_btn.on_click(on_open)
view.param.watch(on_view, "value")
all_points.param.watch(on_all_points, "value")

pn.Column(
    pn.FlexBox(                            # wraps, so no control falls off a narrow window
        pn.pane.Markdown("## trappytv", margin=(0, 20, 0, 10)),
        picker, open_btn, view, all_points, update_btn,
        *([] if os.environ.get("LOGIN") == "off" else [pn.pane.HTML('<a href="/logout">Log out</a>', align="end")]),
        align_items="flex-end", sizing_mode="stretch_width",
    ),
    update_note,
    status,
    plot_area,
    sizing_mode="stretch_width",
).servable(title="trappytv")
