# FolderFrame Deployment

Docker and Unraid packaging for [FolderFrame](https://www.folderframe.com/), a folder-based photo and video gallery served by Caddy. Source code for the app is available in the [FolderFrame repository](https://github.com/The-Grog/FolderFrame).

## Quick start with Docker

Choose an existing directory containing only media you intend to expose, plus a persistent configuration directory. The media mount is read-only, but anyone who can reach FolderFrame can download those files.

```sh
mkdir -p /absolute/path/to/folderframe-config

docker run -d \
  --name folderframe \
  --restart unless-stopped \
  -p 8088:8080 \
  --mount type=bind,source=/absolute/path/to/media,target=/media/Library,readonly \
  --mount type=bind,source=/absolute/path/to/folderframe-config,target=/config \
  ghcr.io/the-grog/folderframe-deployment:stable
```

Open `http://SERVER-IP:8088/`. Change the host port if 8088 is already in use.

## Docker Hub mirror

FolderFrame is also published to [Docker Hub](https://hub.docker.com/r/thegrog/folderframe)
after the same multi-platform image has passed the GHCR release checks. GHCR remains
the canonical image source for the Unraid Community Apps template and existing
installations.

```sh
docker pull thegrog/folderframe:stable
docker pull thegrog/folderframe:latest
```

`stable` and `latest` both follow the latest verified stable FolderFrame release.
Docker Hub also receives the matching `vX.Y.Z` application-version tag. Internal
candidate, build, and test tags remain in GHCR only.

### Multiple media folders

Mount every host directory at a unique sibling path below an otherwise unmounted `/media` parent.
FolderFrame presents those paths as top-level albums and its thumbnail and
manifest worker scans them together:

```sh
docker run -d \
  --name folderframe \
  --restart unless-stopped \
  -p 8088:8080 \
  --mount type=bind,source=/absolute/path/to/family,target=/media/Family,readonly \
  --mount type=bind,source=/absolute/path/to/archive,target=/media/Archive,readonly \
  --mount type=bind,source=/absolute/path/to/folderframe-config,target=/config \
  ghcr.io/the-grog/folderframe-deployment:stable
```

Every container destination must be unique and remain under `/media/`, such as
`/media/Library`, `/media/Family`, or `/media/Archive`. Do not bind-mount
`/media` itself: a read-only parent prevents Docker from creating child mount targets.
Keep every media mount read-only. Docker
Compose users can add equivalent entries beneath the service's `volumes` list.
See [Unraid installation](UNRAID.md#additional-media-folders) for the WebGUI
workflow.

Thumbnail generation and the persistent media manifest are enabled by default.
They are stored below `/config` and survive image updates. Originals stay
read-only. Use `-e FOLDERFRAME_THUMBNAILS=false` or
`-e FOLDERFRAME_MANIFEST=false` to disable either feature independently. Both
use `FOLDERFRAME_THUMBNAIL_INTERVAL` (default 3600 seconds).

## Quick start with Docker Compose

Copy `.env.example` to `.env`, set `MEDIA_LIBRARY_PATH` to an absolute existing directory, and optionally set `CONFIG_PATH` or common FolderFrame overrides. The primary library is mounted at `/media/Library`. Then run:

```sh
docker compose up -d
```

To add another library, add this read-only sibling entry to the service's `volumes` list and define `MEDIA_ARCHIVE_PATH` in `.env`:

```yaml
      - type: bind
        source: ${MEDIA_ARCHIVE_PATH:?Set MEDIA_ARCHIVE_PATH in .env to an absolute existing media directory}
        target: /media/Archive
        read_only: true
```

### Migrate an existing `/media` mount

Stop and recreate an older container that bind-mounts its primary library at
`/media`. For `docker run`, change only its destination to `/media/Library`.
For Compose, rename `MEDIA_PATH` to `MEDIA_LIBRARY_PATH`, update to this
`compose.yaml`, and run `docker compose up -d`. Host media stays in place and
existing `folderframe.config.json` does not need editing: `photos/` remains the
browser route. Add further libraries only as read-only siblings such as
`/media/Archive`; never bind-mount `/media` itself. See the
[Unraid migration steps](UNRAID.md#migrate-an-existing-media-mount) for the
WebGUI equivalent.

The default `CONFIG_PATH` is `./config`. The container creates `folderframe.config.json` there on first start.
Compose enables persistent thumbnails and the media manifest by default. Set
`FOLDERFRAME_THUMBNAILS=false` or `FOLDERFRAME_MANIFEST=false` in `.env` to
disable either one.

## Install from Unraid Community Apps

**Available in Unraid Community Apps.**

1. Open the **Apps** tab in Unraid and search for **FolderFrame**.
2. Select FolderFrame.
3. Choose the host media folder that FolderFrame should display. It is mounted read-only inside the container.
4. Keep the default appdata configuration path or choose another persistent directory.
5. Choose an unused host port for the WebUI.
6. Optionally set common FolderFrame defaults; blank fields use the persistent JSON configuration.
7. Click **Apply**, then open the FolderFrame WebUI.

See [Unraid installation](UNRAID.md) for field details, updates, and troubleshooting.

## Configuration

| Setting | Container value | Purpose |
| --- | --- | --- |
| HTTP port | `8080/tcp` | Map any unused host port to this container port. |
| Media path | `/media/Library` and unique sibling paths below `/media/` | Bind-mount one or more dedicated host media directories read-only. Leave `/media` itself unmounted. |
| Configuration path | `/config` | Bind-mount a persistent directory read/write. The default JSON file is created on first start. |
| Thumbnail cache | `/config/thumbnails` | Generated WebP previews inside the persistent configuration mount. |
| Media manifest | `/config/folderframe-data/library.json` | Persistent root index; chunks are stored in `library.d/`. |
| EXIF metadata | `/config/folderframe-data/exif.d/` | Generated allowlisted sidecars plus an internal extraction cache; GPS is off by default. |

FolderFrame requires no database, privileged mode, host networking, PUID, or
PGID. The appdata/configuration directory contains administrator-managed
configuration and, by default, generated thumbnails and manifest files.

Common settings can be supplied with the environment variables documented in [Unraid installation](UNRAID.md). Blank variables defer to `/config/folderframe.config.json`; explicit variables override the corresponding JSON values without rewriting that file.

### Editing `folderframe.config.json`

The container creates `/config/folderframe.config.json` on first start. Edit the
copy in the host directory mounted at `/config`—typically
`/mnt/user/appdata/folderframe/folderframe.config.json` on Unraid—then restart
the container. The file survives image updates.

```json
{
  "sources": [
    {
      "id": "photos",
      "label": "Family Photos",
      "path": "photos/",
      "minVideoDurationSeconds": 0,
      "maxVideoDurationSeconds": 0
    }
  ],
  "defaults": {
    "view": "folders",
    "sort": "filename",
    "autoplay": false
  }
}
```

Keep `path` set to the browser route `photos/`; the host media path belongs in
the Docker bind mount or Unraid **Media Folder** field. When thumbnail or
manifest generation is enabled, the container adds their browser paths to its
runtime copy automatically. Explicit environment variables override matching
JSON settings without changing the persistent file.

Per-library `minVideoDurationSeconds` and `maxVideoDurationSeconds` each default
to zero (disabled). Positive values include videos at both boundaries and
exclude known durations strictly outside the range. Fractions are accepted.
If both are enabled, the minimum must be no greater than the maximum. Unknown
or invalid durations stay visible, including during directory fallback.
Change either limit live in **Gallery options → Edit configuration → Libraries**
for this browser/session or enabled deployment defaults. No manifest rebuild
or media probes are needed.

The configuration is served to browsers, so do not store passwords, tokens,
host filesystem paths, or other secrets in it. See the app's
[complete configuration guide](https://github.com/The-Grog/FolderFrame/blob/main/CONFIGURATION.md)
for sources, profile defaults, URL overrides, and all available settings.

## Apple video compatibility

The original always plays first. When the browser reports a genuine decode or
format failure, the optional FFmpeg service streams H.264/AAC directly. Originals
are untouched, and no converted movies are stored in media or appdata. The
default limit is two software jobs; hardware acceleration is not required.
Transcoded playback is sequential without arbitrary seeking. Native-compatible
media uses no transcoding CPU. See [configuration, security, and limits](TRANSCODING.md).

## Persistent thumbnails and media manifest

Video posters are enabled by default, including installations without an explicit
`FOLDERFRAME_VIDEO_THUMBNAILS` variable. The existing single worker generates one
WebP per supported video with FFmpeg, sequentially and with bounded CPU threads
and timeouts. First scans take longer; unchanged posters reuse source signatures
and size/quality settings. Posters live beside image thumbnails and use the
existing manifest `thumbnailPath`. The gallery loads those images with its video
badges; missing/broken posters fall back once to browser video previews.

Set `FOLDERFRAME_VIDEO_THUMBNAILS=false` to stop new video posters while keeping
image generation and confirmed cached posters for unchanged sources.
`FOLDERFRAME_THUMBNAILS=false` disables all image/video generation; manifest-only
runs never create posters. Generated/reused/failed thumbnail status counters
include both kinds. Unchanged cached failures are informational. To retry a failed
poster, change its source/settings or remove its entry in
`/config/folderframe-data/thumbnail-failures.json`. Missing FFmpeg is reported
once per scan and retries after tooling becomes available. Originals stay
read-only; temporary output is validated before atomic replacement. Startup,
scheduled, and manual Refresh scans use this same implementation.

One background worker invokes the release-provided `generate_thumbnails.py`
helper at startup and at the configured interval.

- `FOLDERFRAME_THUMBNAILS`: `true` by default. Writes WebP previews under
  `/config/thumbnails` and adds `thumbnailPath: "thumbnails/"` at runtime.
- `FOLDERFRAME_MANIFEST`: `true` by default. Writes
  `/config/folderframe-data/library.json` plus `library.d/*.json` and adds
  `manifestPath: "folderframe-data/library.json"` at runtime.
- `FOLDERFRAME_THUMBNAIL_INTERVAL`: shared scan interval, default `3600`
  seconds (range `60`-`86400`).
- `FOLDERFRAME_THUMBNAIL_SIZE`: maximum edge, default `480` (range
  `64`-`4096`); `FOLDERFRAME_THUMBNAIL_QUALITY`: default `80`.

Both enabled uses one thumbnail-plus-manifest helper run. Manifest only uses
`--manifest-only`; thumbnails only omits manifest arguments. Unchanged
manifest directories are reused by directory mtime. New, changed, and deleted
folders appear on the next scan, and stale manifest chunks are removed. A
missing or invalid manifest causes a logged full rebuild. Helper failures are
logged but do not stop Caddy.

Thumbnail failures are stored in
`/config/folderframe-data/thumbnail-failures.json`, keyed by relative path,
size, and modification time. Unchanged failures are skipped on later scans;
changed or replaced sources are retried. A few failed previews produce a
`scan complete with warnings` result instead of failing an otherwise
valid manifest scan. The latest structured result is stored in
`/config/folderframe-data/worker-status.json`: it reports `outcome: "running"`
while a scan is active. The previous valid manifest remains usable until the
helper atomically publishes its replacement; completion then replaces the
running status with the detailed final result. The worker log summarizes media
files, generated previews, new preview failures, and unchanged failures
skipped. Only scanner/helper or manifest failures report `scan failed`.
Warnings describe operations that failed during the current scan. Unchanged
files skipped from the preview-failure cache are informational: the scan can
complete cleanly even though those previews may remain unavailable. Cached
preview failures are retried when the source signature changes.
The container serves only this status file at
`/folderframe-data/worker-status.json` and adds that path to its generated
browser configuration whenever the worker is enabled. FolderFrame polls it to
show a compact update indicator. The existing manifest stays usable while a
scan runs or fails; a completed status offers an explicit browser-side Reload
Library action and never starts a server scan.

Successful preview signatures are stored separately in
`/config/folderframe-data/thumbnail-cache.json` (override with
`FOLDERFRAME_THUMBNAIL_CACHE_PATH`). Matching size and nanosecond mtime allow a
WebP preview to be reused; a changed source is regenerated even if an old WebP
is newer. After complete source discovery, orphaned generated WebPs and empty
preview directories are pruned. Incomplete discovery retains uncertain previews.
The first upgraded scan may reconcile previews that lack trusted signatures.

JPEG, PNG, WebP, GIF, HEIC, and HEIF thumbnails are supported through Pillow
and pillow-heif. Videos are indexed but do not receive generated thumbnails.
The image's pinned FFmpeg package also supplies `ffprobe`; compatible core
releases use it to publish optional video durations for grid
badges. Failed optional duration reads do not fail or warn the worker scan.
Original media is never modified.

When supported image EXIF exists, the same worker also writes allowlisted
metadata sidecars under `/config/folderframe-data/exif.d/` and adds optional
`captureDate` and `exifPath` fields to manifest records. GPS extraction
remains off; the deployment worker does not enable the generator's opt-in
`--include-gps` option. Sidecars are served for future metadata UI support,
but the current client does not fetch them.

For large Immich libraries, the first scan can take substantial time and
appdata space. Later runs reuse unchanged directory records. Use a conservative
interval for large arrays. `scanCache` remains a separate browser option and
is neither required nor replaced by this manifest.

To force a full manifest rebuild, stop the container, delete only
`/config/folderframe-data/library.json` and
`/config/folderframe-data/library.d/` from appdata, then start it. Deleting
all appdata also resets custom configuration and thumbnails; first startup
recreates defaults and performs a full scan.

Advanced overrides are `FOLDERFRAME_MEDIA_PATH`,
`FOLDERFRAME_THUMBNAIL_PATH`, `FOLDERFRAME_MANIFEST_PATH`,
`FOLDERFRAME_THUMBNAIL_FAILURE_CACHE_PATH`, and
`FOLDERFRAME_WORKER_STATUS_PATH`. Keep the
manifest filename `library.json`; public access is deliberately limited to
`/folderframe-data/library.json`, `/folderframe-data/library.d/*.json`,
`/folderframe-data/exif.d/*.json`, `/folderframe-data/worker-status.json`, and
the thumbnail route. Internal caches and dotfiles,
including the EXIF extraction cache, are not served.

### Installed version in About

About FolderFrame is last in both app options menus. Published images stamp
`/srv/app/build-info.json` with the same release, app revision, and deployment
revision used in the image labels. The public file contains no configuration or
media information and is served with the existing app asset cache policy.

Local builds default to **Development / unknown version**. For a clean release
checkout, supply `APP_VERSION`, `APP_REVISION`, and `DEPLOYMENT_REVISION` as Docker
build arguments; do not stamp modified source as an unchanged release. Both
architecture smoke tests check the served metadata against the image labels.

### Large-library cache reuse

Thumbnail validation records are retained for every generated image thumbnail and
video poster; there is no fixed entry cap. Existing JSON caches remain compatible.
Previously discarded records may require a one-time regeneration, especially for
video posters, before subsequent scans can reuse them reliably. Do not delete
working caches as part of the upgrade.

Unchanged thumbnail, failure, and metadata caches and manifest files are not
rewritten. Cache `updatedAt` and manifest `generatedAt` timestamps change only when
the corresponding file is published; use worker status for the latest scan time.
Worker status still updates after every run, including runs with no media changes.
Changed files are replaced atomically. A one-entry cache change still rewrites that
JSON cache; this is not an in-place record store. The worker still loads caches and
checks source files, so very large libraries require adequate RAM and scan time.
Records for unvisited sources are retained when discovery is incomplete; complete
scans remove obsolete records and safely reconcile orphaned thumbnails.


### Choosing the library scan interval

`FOLDERFRAME_THUMBNAIL_INTERVAL` controls the shared thumbnail, metadata, and
manifest scan. Its name is retained for compatibility; the Unraid template labels
it **Library Scan Interval**. The default stays **3600 seconds (one hour)**, with
an allowed range of 60-86400 seconds.

| Library use | Suggested starting interval | Value |
| --- | --- | --- |
| Regular additions and reasonably quick scans | 1 hour (default) | `3600` |
| Large library with occasional additions | 6 hours | `21600` |
| Mostly unchanged archive | 24 hours | `86400` |

The worker scans at startup, then waits the configured interval **after a scan
finishes**. Manual Refresh can request work sooner and resets the scheduled wait
after that work finishes. Scans remain sequential. For a multi-million-item
library, start with six hours and adjust using measured scan duration and how
quickly new media needs to appear. Use Refresh after imports when immediate
updates are needed. A longer interval reduces repeated traversal and disk activity;
it does not replace correct cache reuse or establish a supported library-size limit.

## Supported architectures

FolderFrame `v0.8.6` is published as a verified multi-platform image index for
`linux/amd64` and `linux/arm64`. Its GHCR and Docker Hub digest is
`sha256:bfd43c100e2a715bbb1d48e8e73eaf5db67b94a512328f5971358b4ec146384b`.
It was built from core revision `5b284132d87ffbc7c9aaeae7f94d0044d70c1ecb` and deployment revision
`9009656e833a609b918c379f18d710a1bb0544f1`. Docker automatically selects the matching image for the host.
A Raspberry Pi requires a 64-bit operating system and an ARM64-capable model;
`linux/arm/v7` and other 32-bit Pi installations are not supported by this image.
Native ARM hardware performance and browser playback validation remain open.
The release workflow builds each platform once, pushes it under a run-scoped
candidate tag, and smoke-tests that immutable digest. It then verifies the combined
candidate index before moving any release tag. ARM64 currently runs under QEMU on
the GitHub-hosted AMD64 builder. That verifies container execution and real
JPEG/HEIF decoding, thumbnail and EXIF/manifest generation, incremental reuse,
worker status, Caddy serving, and FFmpeg fallback under emulation; it is not a
substitute for native Raspberry Pi performance and browser playback testing.

Maintainers can build and load either platform locally after preparing the
release checkout under `upstream/`:

```sh
docker buildx create --use --name folderframe-builder
docker run --privileged --rm tonistiigi/binfmt --install arm64
docker buildx build --platform linux/amd64 --load -t folderframe:amd64 .
scripts/smoke_container.sh folderframe:amd64 linux/amd64 x86_64 APP_SHA
docker buildx build --platform linux/arm64 --load -t folderframe:arm64 .
scripts/smoke_container.sh folderframe:arm64 linux/arm64 aarch64 APP_SHA
```

After a future authorized release, inspect the remote index and require both
platform descriptors:

```sh
docker buildx imagetools inspect ghcr.io/the-grog/folderframe-deployment:stable
docker buildx imagetools inspect --raw \
  ghcr.io/the-grog/folderframe-deployment:stable > image-index.json
python3 scripts/verify_image_index.py image-index.json
```

Native ARM64 validation remains required before claiming Raspberry Pi hardware
performance or browser/device playback support. Run the same ARM64 smoke command
on a native 64-bit ARM Docker host, then verify the gallery and representative
HEIF/video playback in that device's browser.
## Image tags

- `stable`: latest stable FolderFrame release that passed deployment tests. Recommended for normal installs.
- `vX.Y.Z`: identifies the core application release. A packaging rebuild can move
  this image tag; use `image@sha256:...` for immutable pinning and rollback.
- `build-<app-sha>-<deployment-sha>`: identifies both the app and packaging revisions.
- `test`: most recently promoted tested build; intended for deployment testing rather than normal installs.
- `candidate-<run-id>-<attempt>[-<architecture>]`: temporary workflow candidates;
  they may exist even when validation fails and are not release tags.

Updates never modify a running container automatically. Pull the image and recreate the container, or use your platform's container update function. Read the [FolderFrame releases](https://github.com/The-Grog/FolderFrame/releases) before updating.

## Security and exposure

- There is no authentication or TLS inside this container.
- The generated configuration is publicly readable by anyone who can reach the app. Never put secrets in it.
- Anyone who can reach the service can browse and download mounted media.
- Use a dedicated media directory. Do not mount a whole share, home directory, source repository, secrets, or symlinks to private locations.
- Read-only prevents writes from the container; it does not prevent downloads.
- Keep the service on a trusted network unless you add authentication and TLS through a separately managed reverse proxy or access layer.
- Do not run privileged or expose the Caddy admin API.

## What the image contains

The image contains Caddy plus an explicit allowlist of FolderFrame runtime assets fetched from a published release. It contains no sample media, personal paths, repository metadata, or private planning files.

## Support

Report packaging, Docker, and Unraid issues in [FolderFrame Deployment issues](https://github.com/The-Grog/FolderFrame-Deployment/issues). Report application behavior in [FolderFrame issues](https://github.com/The-Grog/FolderFrame/issues).

Maintainer release and verification procedures are documented in [MAINTAINERS.md](MAINTAINERS.md).

## Deployment editing

**Off by default.** FolderFrame has no built-in login. Anyone who can
reach an enabled editor can change shared defaults, including display
and GPS visibility. Keep the switch off on public galleries or restrict
access to the gallery and API through your proxy. You can enable it just
while editing and disable it again afterward.

Set `FOLDERFRAME_CONFIG_EDITOR=true` in Compose's `.env` or the container
environment and recreate the container. Open **Gallery options → Edit
configuration → Deployment defaults**. Browser preferences are separate.
The editor needs writable appdata and a compatible gallery version. It works
with transcoding and manual Refresh disabled.

Under **Slideshow**, **Blurred background** defaults to **Off**, including in
TV mode. Set `"blurredBackground"` to `"photos"` or `"all"` in the shared
defaults, main gallery or embed settings to enable it. Video backdrops use
available generated posters. Browser preferences and URL overrides follow
the normal settings precedence.

**Save as deployment defaults** updates `/config/folderframe.config.json`
and regenerates the public runtime JSON. The server checks the revision and
rejects changes to managed fields. For example, a slideshow interval set in
the container locks only the shared interval. Clear that variable and
recreate the container to use the underlying JSON value. Library IDs,
mounts, paths, worker settings and the editor switch stay outside the editor.

With `FOLDERFRAME_MANIFEST=false`, mounted libraries saved as **Manifest only**
use **Directory** until you enable manifest generation again. Options shows
Discovery as managed during that time. The saved choice stays in appdata.

When switching to **Manifest only**, the browser checks every selected
library's index. The API independently reads the local index for mounted
libraries (`photos/` paths). It resolves chunk URLs against the public
manifest URL using the verified request origin. Each visible top-level folder
must reference a file inside the index directory on the same origin. A
reference to the index itself is invalid.

The API does not fetch external indexes. Direct API clients must check those
indexes before saving. Neither check downloads chunks, so availability and
contents are verified only when the gallery loads each chunk.

If a save fails, check appdata permissions and free space, then reload to
check the current values before retrying. For manual recovery, disable the
editor, restore your backed-up JSON in appdata and restart. To reach Options
when controls are hidden, use `?controls=1&tv=0&autoplay=0&remember=0`.

### Shared Hidden Items

Set `"allowHide": true` for the library in `sources` to offer **Hide from
gallery**, **Hide folder**, and **Gallery Options → Hidden Items** editing. All
devices is available when `FOLDERFRAME_CONFIG_EDITOR=true` and appdata is
writable. This browser keeps a separate local list. Shared and browser lists
are additive, and only deployment editing can remove a shared exclusion.

The container reads and serves `/config/folderframe.hidden.json` independently
of configuration saves and library scans. Back up and restore it alongside
`folderframe.config.json`. Disabling the editor leaves the shared list active.
The worker and the media mount need no write access for this feature.

```json
{
  "version": 1,
  "sources": {
    "photos": {
      "files": ["Vacation/IMG_1234.JPG"],
      "folders": ["Screenshots", "Vacation/Outtakes"]
    }
  }
}
```

Use the stable source ID and exact, library-relative paths. A folder hides
current and future descendants. Removing its entry preserves independent
exclusions inside it. Missing files retain their entries. Renamed or moved
items have a new path. Fix an invalid JSON file before using the editor.
Concurrent saves are checked against the list revision.

Use Actions in Hidden Items to exchange plain-text lists. End folder paths
with `/` in pasted text. Review ambiguous filenames and invalid entries before
saving. A static host can serve the same JSON next to the gallery config.
Other devices pick up changes on a gallery refresh or reload.

This is a visibility setting. Original files and their direct URLs remain
accessible. The public JSON can disclose file and folder names. Filesystem
ignore markers and automatic media filters remain independent.

### HTTPS behind a reverse proxy

Leave `FOLDERFRAME_PUBLIC_ORIGIN` blank for direct HTTP access. If an outer
proxy terminates HTTPS and forwards HTTP to the bundled Caddy server, set
`FOLDERFRAME_PUBLIC_ORIGIN=https://photos.example.org` in the container
environment and recreate the container. Use the exact origin shown by
`window.location.origin`, including a nonstandard port such as `:8443`.
Omit the path, trailing slash and default `:443`.

Preserve the browser's original Host header including the port. For nginx,
use `proxy_set_header Host $http_host;`. When set, only that HTTPS origin
and matching Host are accepted for deployment saves and manual Refresh.
Direct HTTP requests to either action will return 403. The setting does
not enable editing or restrict who can visit the site. Keep the backend
private and apply access restrictions at your proxy.

### Optional IP restrictions for deployment editing

You can let one computer edit deployment defaults while everyone else uses
the gallery and browser preferences. Restrict both reads and writes to
`/folderframe-api/config`. Leave `/folderframe-api/capabilities` available
to viewers because video playback also uses it. The rules below leave
Manual Refresh, transcoding and the public `/folderframe.config.json` alone.

**Before enabling editing**, make the proxy the only way viewers can reach
FolderFrame. Otherwise they can bypass the rule using the container's
published port. Use the setup that matches where your proxy runs.

- **Proxy on the Docker host.** Replace the Compose port mapping with
  `"127.0.0.1:8088:8080"`. See [Docker's port publishing guidance](https://docs.docker.com/engine/network/port-publishing/)
  for the localhost limitation on Docker versions before 28.
- **Proxy in Docker.** Put both containers on a private Docker network,
  remove FolderFrame's published port and replace `127.0.0.1:8088` below
  with `folderframe:8080`. Only attach trusted containers to this network.

These examples use a **trusted LAN** with a single HTTP proxy on port 8090.
Choose one proxy and replace `192.0.2.10` with the editor computer's LAN
address. Reserve it in DHCP. A CIDR range allows every address in that
range. An IP rule grants access to anyone using that address. Keep existing
authentication and TLS in place on networks where you need them.

#### nginx

Add this server block inside `http`. The [nginx access rules](https://nginx.org/en/docs/http/ngx_http_access_module.html)
run in order, so keep `deny all` last.

```nginx
server {
    listen 8090;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Proto $scheme;

    location = /folderframe-api/config {
        allow 192.0.2.10;
        deny all;
        proxy_pass http://127.0.0.1:8088;
    }

    location / {
        proxy_pass http://127.0.0.1:8088;
    }
}
```

#### Caddy

Use this site block in the **external proxy's** Caddyfile. FolderFrame's
bundled Caddy continues to serve the app on container port 8080.

```caddyfile
http://:8090 {
	@blockedEditor {
		path /folderframe-api/config
		not remote_ip 192.0.2.10
	}
	respond @blockedEditor 403
	reverse_proxy 127.0.0.1:8088
}
```

Both examples assume viewers connect directly to the proxy.
[Caddy's `remote_ip`](https://caddyserver.com/docs/caddyfile/matchers#remote-ip)
matches the connecting peer. If another proxy sits in front, apply the
rule at the first trusted proxy that sees the client address. Allowing a
shared proxy's address could grant editing to every viewer behind it.

#### Verify the restriction

1. Validate and reload the proxy. From a second device, confirm that the
   direct FolderFrame port is unreachable and that opening
   `/folderframe-api/config` through the proxy returns HTTP 403.
2. Enable `FOLDERFRAME_CONFIG_EDITOR=true` and recreate FolderFrame.
   Open the gallery through the proxy on both devices.
3. The allowed computer should see **Deployment defaults** under
   **Gallery options → Edit configuration**. The other device should see
   only browser settings. Both should still load the gallery and receive
   JSON from `/folderframe-api/capabilities`.

## Manual Refresh

With the persistent manifest enabled, the container advertises a same-origin **Refresh** endpoint. Refresh requests the existing incremental thumbnail/metadata/manifest worker; it does not start a second generator or force regeneration of unchanged files. One pending request is coalesced while a scan is active, accepted work survives a worker restart, and bounded outcome plus coalesced-ID history lets clients reconcile an accepted request after later scans or reconnects. Retrying an ambiguous request with the same client ID is idempotent, including when it joined another pending request. Set `FOLDERFRAME_MANUAL_REFRESH=false` to disable the endpoint while keeping scheduled scans. Anyone able to use an unprotected WebUI can request a scan, so preserve the same reverse-proxy authentication boundary for `/folderframe-api/refresh`.
