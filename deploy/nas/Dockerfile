# trappytv-server: Panel/Bokeh app with HoloViews + Datashader, for the Synology NAS.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    # The root filesystem is read-only at run time; caches go to the /tmp tmpfs.
    NUMBA_CACHE_DIR=/tmp/numba \
    MPLCONFIGDIR=/tmp/mpl \
    HOME=/tmp \
    PYTHONPATH=/app

COPY requirements.txt /tmp/requirements.txt
COPY requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir -r /tmp/requirements.txt -c /tmp/requirements.lock \
 && rm /tmp/requirements.txt /tmp/requirements.lock

COPY app /app
# The trappytv and analysis packages, copied next to the app before building (see README.md).
COPY trappytv /app/trappytv
# The notebooks' analysis functions, for the overlay columns (trappytv.cellset).
COPY analysis /app/analysis
WORKDIR /app

EXPOSE 5006
# The user is set in compose.yaml (APP_UID/APP_GID), so the cache folder's
# owner on the NAS decides it. Never root.
USER 65534:65534

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:5006/liveness', timeout=4).status == 200 else 1)"

CMD ["sh", "/app/start.sh"]
