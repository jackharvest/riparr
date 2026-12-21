# Riparr in a container. Build it from the top of the repository:
#
#   docker build -f docker/Dockerfile -t riparr .
#
# MakeMKV is not in here and must not be: it is GuinpinSoft's, and its licence is between
# them and whoever runs it. It is downloaded and built when that person accepts it in the
# web interface, exactly as on the box, and kept in /config. libdvdcss is built on first
# start and kept the same way.
FROM debian:trixie-slim

# libavcodec, libssl and libexpat are what MakeMKV links against. The compiler is not
# here: it is wanted once, is bigger than everything else put together, and the install
# scripts fetch it when they need it. ffmpeg likewise, for AAC and ALAC only.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl python3 python3-venv tzdata util-linux procps \
      eject sg3-utils lsscsi smbclient \
      cd-paranoia libcdio-utils flac lame opus-tools vorbis-tools libarchive-tools \
      dvdbackup genisoimage \
      libavcodec61 libavutil59 libexpat1 libssl3t64 zlib1g \
 && rm -rf /var/lib/apt/lists/*

COPY server/requirements.txt /opt/riparr/server/requirements.txt
RUN python3 -m venv /opt/riparr/.venv \
 && /opt/riparr/.venv/bin/pip install --no-cache-dir -q -r /opt/riparr/server/requirements.txt

COPY LICENSE /opt/riparr/LICENSE
COPY packaging/makemkv-manifest.json /opt/riparr/packaging/
COPY server/riparr /opt/riparr/server/riparr
COPY server/static /opt/riparr/server/static

# The root side of the installs the web interface asks for. There is no systemd in here,
# so the entrypoint watches for the requests; a .path unit being present is how the
# service knows that one of them will be answered.
COPY packaging/makemkv-manifest.json packaging/makemkv-run.sh tools/makemkv-install.sh \
     packaging/cdtools-install.sh packaging/dvdtools-install.sh /usr/local/lib/riparr/
COPY packaging/riparr-makemkv.path packaging/riparr-cdtools.path \
     packaging/riparr-dvdtools.path /etc/systemd/system/
COPY docker/entrypoint.sh /usr/local/bin/riparr-entrypoint
RUN chmod 0755 /usr/local/lib/riparr/*.sh /usr/local/bin/riparr-entrypoint \
 && useradd --system --home-dir /config --shell /usr/sbin/nologin riparr \
 && mkdir -p /config /library

ENV RIPARR_APPLIANCE=1 \
    RIPARR_CONTAINER=1 \
    RIPARR_PORT=9797 \
    RIPARR_DB=/config/riparr.db \
    RIPARR_LIBRARY_MOUNT=/library \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# No VOLUME for /config or /library: Docker would quietly invent an empty one for
# whichever was forgotten, and Riparr could not tell and say so.
EXPOSE 9797
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD curl -fsS "http://127.0.0.1:${RIPARR_PORT}/api/setup/state" >/dev/null || exit 1

ENTRYPOINT ["/usr/local/bin/riparr-entrypoint"]
