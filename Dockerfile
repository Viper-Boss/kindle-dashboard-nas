FROM python:3.15-alpine@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b AS fonts
RUN apk add --no-cache font-dejavu font-noto-cjk

FROM python:3.15-alpine@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8787 \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apk upgrade --no-cache && apk add --no-cache tzdata
COPY --from=fonts /usr/share/fonts /usr/share/fonts

RUN python -m pip install --no-cache-dir --upgrade pip==26.3.1

COPY requirements.txt .
# CVE-2026-137940: the renderer never needs ImageMath. Exclude the
# native operators and their wrapper from the same layer that installs PIL.
RUN pip install --no-cache-dir -r requirements.txt \
    && python -c "from pathlib import Path; import PIL; p=Path(PIL.__file__).parent; files=[p/'ImageMath.py',*p.glob('_imagingmath*.so'),*(p/'__pycache__').glob('ImageMath.*.pyc')]; [f.unlink() for f in files]" \
    && python -c "import importlib.util as u; from PIL import Image, ImageFont, ImageDraw; assert all(u.find_spec('PIL.'+n) is None for n in ('ImageMath','_imagingmath'))"
RUN python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3.15/ensurepip

# Prefer the stable update. During ARM64 mirror lag, accept only this signed
# SQLite build from Alpine, without adding an edge repository to the image.
RUN (apk add --no-cache 'sqlite-libs>=3.54.1-r1' || \
     apk add --no-cache --repository https://dl-cdn.alpinelinux.org/alpine/edge/main 'sqlite-libs=3.55.0-r0') \
    && apk add --no-network ca-certificates-bundle alpine-baselayout-data \
    && apk del --no-network --no-scripts busybox busybox-binsh ssl_client ca-certificates alpine-baselayout apk-tools musl-utils \
    && exec python -c "import pathlib,sqlite3,ssl; assert not pathlib.Path('/bin/busybox').exists(); assert ssl.create_default_context().cert_store_stats()['x509_ca']; sqlite3.connect(':memory:').execute('select 1')"

COPY ui/ ./ui/
COPY app.py proxy_admin.py admin_ui.py admin_extensions.py management.py maintenance.py traffic_stats.py web_auth.py service_watchdog.py ./

EXPOSE 8787
CMD ["python", "app.py"]
