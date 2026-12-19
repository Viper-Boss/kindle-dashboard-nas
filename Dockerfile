FROM python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc AS fonts
RUN apk add --no-cache font-dejavu font-noto-cjk

FROM python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8787 \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apk upgrade --no-cache && apk add --no-cache tzdata
COPY --from=fonts /usr/share/fonts /usr/share/fonts

RUN python -m pip install --no-cache-dir --upgrade pip==26.2.2

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3.12/ensurepip

# Prefer the stable update. During ARM64 mirror lag, accept only this signed
# SQLite build from Alpine, without adding an edge repository to the image.
RUN (apk add --no-cache 'sqlite-libs>=3.54.1-r1' || \
     apk add --no-cache --repository https://dl-cdn.alpinelinux.org/alpine/edge/main 'sqlite-libs=3.55.0-r0') \
    && apk add --no-network ca-certificates-bundle alpine-baselayout-data \
    && apk del --no-network --no-scripts busybox busybox-binsh ssl_client ca-certificates alpine-baselayout apk-tools musl-utils \
    && exec python -c "import pathlib,sqlite3,ssl; assert not pathlib.Path('/bin/busybox').exists(); assert ssl.create_default_context().cert_store_stats()['x509_ca']; sqlite3.connect(':memory:').execute('select 1')"

COPY app.py proxy_admin.py admin_ui.py admin_extensions.py management.py maintenance.py traffic_stats.py web_auth.py service_watchdog.py ./

EXPOSE 8787
CMD ["python", "app.py"]
