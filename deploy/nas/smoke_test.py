"""Runs in the new image before it goes live: opens an atlas, draws the whole view."""
import sys,time,resource; sys.path.insert(0,"/app")
import numpy as np
from infra import served_cell
from trappytv import TrappyTV
for rel in sys.argv[1:]:
    t=time.time(); cell,conv=served_cell(rel); print(rel,"loaded, converted" if conv else "cached",round(time.time()-t,1),"s",flush=True)
    tv=TrappyTV(cell); tv.view_split(split_no=0)
    t=time.time(); tv.view_all(sample=1,interactive_points=20000); print(" whole view",round(time.time()-t,2),"s; title:",tv.fig.title.text)
    img=tv.raster_points_source.data["image"][0]; full=((img>>24)>0).mean()
    print(" points drawn",len(tv._raster_points),"of",len(tv.df),"; pixels filled",round(100*full,1),"%"); assert len(tv._raster_points)>0.9*len(tv.df)
    x0,x1,y0,y1=tv._raster_range; cx,cy=(x0+x1)/2,(y0+y1)/2; w=(x1-x0)/20
    for n in range(3):
        t=time.time(); tv._shade(cx-w,cx+w,cy-w,cy+w); print(" zoom redraw",round(time.time()-t,3),"s")
    t=time.time(); tv._shade(x0,x1,y0,y1); print(" full redraw",round(time.time()-t,3),"s")
    if tv.raster_overlays:
        tv.checkboxes.active=list(range(len(tv.raster_overlays)))
        t=time.time(); tv._shade(x0,x1,y0,y1); print(" full redraw with",len(tv.raster_overlays),"overlays",round(time.time()-t,2),"s")
        t=time.time(); tv._shade(cx-w,cx+w,cy-w,cy+w); print(" zoom redraw with overlays",round(time.time()-t,2),"s")
        for o in tv.raster_overlays:
            n=int(np.isfinite(o["frame"].x.to_numpy()).sum()); print("  ",o["x"],n,"points"); assert len(o["frame"])==len(tv.df)
            assert ((o["source"].data["image"][0]>>24)>0).any()
        tv.checkboxes.active=[]; tv._shade(x0,x1,y0,y1); assert not any(o["source"].data["image"] for o in tv.raster_overlays)
        tv.checkboxes.active=[0]             # left on: changing the view must cope
    t=time.time(); n=tv.set_all_points_interactive(True); mb=sum(v.nbytes for v in tv.dense_source.data.values())/1e6
    print(" all points interactive:",n,"points,",round(mb),"MB,",round(time.time()-t,2),"s"); assert n==len(tv.df)
    assert tv.hover.renderers==[tv.dense_renderer]; tv.set_all_points_interactive(False); assert tv.hover.renderers==[tv.scatter]
    tv.set_all_points_interactive(True)      # left on: changing the view must remove it
    tv.view_ensemble(xycols=("x","y")); tv.view_split(split_no=0); assert tv.dense_renderer is None
print("peak MiB",resource.getrusage(resource.RUSAGE_SELF).ru_maxrss//1024); print("SMOKE-OK")
