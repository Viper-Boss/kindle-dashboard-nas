FROM python:3.15-alpine@sha256:13776e2caf0d34b5e76aedb7cec8682d4912b694e2cfda15ec7391124c1d211b
RUN apk upgrade --no-cache \
    && python -m pip install --no-cache-dir --upgrade pip==26.2.2
COPY requirements.txt /tmp/proxy-requirements.txt
RUN python -m pip install --no-cache-dir -r /tmp/proxy-requirements.txt
RUN python -m pip uninstall -y pip \
    && rm -rf /usr/local/lib/python3.15/ensurepip /tmp/proxy-requirements.txt
# Prefer the stable update. During ARM64 mirror lag, accept only this signed
# SQLite build from Alpine, without adding an edge repository to the image.
RUN (apk add --no-cache 'sqlite-libs>=3.54.1-r1' || \
     apk add --no-cache --repository https://dl-cdn.alpinelinux.org/alpine/edge/main 'sqlite-libs=3.55.0-r0') \
    && apk add --no-network ca-certificates-bundle alpine-baselayout-data \
    && apk del --no-network --no-scripts busybox busybox-binsh ssl_client ca-certificates alpine-baselayout apk-tools musl-utils \
    && exec python -c "import pathlib,sqlite3,ssl; assert not pathlib.Path('/bin/busybox').exists(); assert ssl.create_default_context().cert_store_stats()['x509_ca']; sqlite3.connect(':memory:').execute('select 1')"
WORKDIR /app
