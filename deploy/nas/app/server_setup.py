"""Runs once when the server starts (panel serve --setup): schedules the cache sweep
and compiles Datashader's code before the first whole view."""
import panel as pn

from infra import sweep_cache

# Runs now, then every hour, once per server process.
pn.state.schedule_task("trappytv_cache_sweep", sweep_cache, period="1h")


def _warm_datashader():
    """Compile Datashader's numba code once at start, not in the first whole view."""
    import datashader as ds
    import datashader.transfer_functions as tf
    import pandas as pd
    from bokeh.palettes import Viridis256

    pts = pd.DataFrame({"x": [0.0, 1.0, 0.5], "y": [0.0, 1.0, 0.5]})
    agg = ds.Canvas(plot_width=4, plot_height=4).points(pts, "x", "y")
    tf.shade(agg, cmap=list(Viridis256), how="eq_hist", min_alpha=60)


_warm_datashader()
