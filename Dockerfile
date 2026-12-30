FROM caddy:2-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
ARG FFMPEG_VERSION=8.1.4-r0
ARG APP_VERSION=""
ARG APP_REVISION=""
ARG DEPLOYMENT_REVISION=""
LABEL org.opencontainers.image.version="$APP_VERSION" \
      org.opencontainers.image.revision="$APP_REVISION" \
      io.folderframe.deployment-revision="$DEPLOYMENT_REVISION"

# upstream is checked out at the published release's immutable commit.
# Never copy the entire repository or media directories.
COPY upstream/index.html upstream/embed.html upstream/styles.css upstream/app.js upstream/about.js upstream/options.js upstream/settings.js upstream/resilience.js /srv/app/
COPY upstream/vendor/ /srv/app/vendor/
COPY upstream/THIRD_PARTY_NOTICES.md /srv/app/THIRD_PARTY_NOTICES.md
COPY upstream/LICENSE /srv/app/LICENSE
COPY upstream/scripts/write_build_info.py /tmp/write_build_info.py
COPY upstream/folderframe.config.json /usr/share/folderframe/folderframe.config.json
COPY upstream/generate_thumbnails.py /usr/share/folderframe/generate_thumbnails.py
COPY upstream/docs/images/folderframe-logo.png upstream/docs/images/folderframe-logo-back.png upstream/docs/images/folderframe-icon.png /srv/app/docs/images/
COPY upstream/LICENSE /usr/share/licenses/folderframe/LICENSE
COPY Caddyfile /etc/caddy/Caddyfile
COPY docker-entrypoint.sh /usr/bin/folderframe-entrypoint
COPY thumbnail_worker.py /usr/share/folderframe/thumbnail_worker.py
COPY transcode_service.py service_runner.py refresh_control.py config_editor.py hidden_files.py /usr/share/folderframe/

# `/media` is an image-owned mount parent. Do not bind-mount it read-only:
# Docker must be able to create sibling bind targets below it.
RUN apk add --no-cache jq python3 py3-pip py3-pillow "ffmpeg=${FFMPEG_VERSION}" \
    && python3 -m pip install --no-cache-dir --break-system-packages --no-deps pillow-heif==1.5.0 \
    && rm -rf /media/cdrom /media/floppy /media/usb \
    && mkdir -p /media /config /run/folderframe \
    && chmod 0755 /usr/bin/folderframe-entrypoint \
    && chmod 0755 /usr/share/folderframe/thumbnail_worker.py \
    && chmod 0755 /usr/share/folderframe/generate_thumbnails.py \
    && python3 /tmp/write_build_info.py --version "$APP_VERSION" --revision "$APP_REVISION" --deployment-revision "$DEPLOYMENT_REVISION" --output /srv/app/build-info.json \
    && rm /tmp/write_build_info.py \
    && caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile

VOLUME ["/config"]
EXPOSE 8080
ENTRYPOINT ["/usr/bin/folderframe-entrypoint"]
CMD ["caddy", "run", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile"]
