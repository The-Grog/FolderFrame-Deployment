"""Build public runtime settings and apply scoped changes to persistent defaults."""
from contextlib import contextmanager, ExitStack
from copy import deepcopy
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from refresh_control import locked

SORT = ('filename', 'filename-desc', 'oldest', 'newest')
INVALID_MANIFEST_NAME = re.compile(r'[/\\\x00-\x1f\ud800-\udfff]')
# Keep in sync with isImageFile and isVideoFile in the gallery.
MEDIA_SUFFIX = re.compile(
    r'\.(?:jpe?g|png|webp|gif|avif|bmp|heic|heif|mp4|mov|webm|m4v|avi|wmv|asf|mpg|mpeg|mkv|3gp|3g2)$',
    re.IGNORECASE | re.ASCII)
CHOICES = {
    'view': ('folders', 'all'), 'sort': SORT, 'folderSort': SORT,
    'sortDateSource': ('capture', 'mtime'), 'imageMode': ('fit', 'original'),
    'gridDensity': ('comfortable', 'compact', 'spacious'),
    'videoTranscodeFallback': ('auto', 'off'),
}
FLAGS = {'shuffle', 'autoRefresh', 'tvMode', 'autoplay', 'rememberPreferences',
         'controls', 'showFilenames', 'showDownloadButton', 'showCopyButton',
         'showButtonLabels', 'showExifPanel', 'showGps'}
LIBRARY = {'label', 'scanCache', 'hideLivePhotoCompanions', 'minVideoDurationSeconds', 'discoveryMode'}
SETTINGS = FLAGS | CHOICES.keys() | {'interval', 'refreshInterval', 'album', 'source'}
# One ownership map for startup, editor locks and saves. Blank means inherit JSON.
ENV = {
    'STARTING_VIEW': ('defaults', 'view'), 'DEFAULT_SORT': ('defaults', 'sort'),
    'SLIDESHOW_INTERVAL': ('defaults', 'interval'), 'IMAGE_MODE': ('defaults', 'imageMode'),
    'AUTOPLAY': ('defaults', 'autoplay'), 'SHUFFLE': ('defaults', 'shuffle'),
    'GALLERY_REFRESH_INTERVAL': ('index', 'refreshInterval'),
    'EMBED_REFRESH_INTERVAL': ('embed', 'refreshInterval'),
    'REMEMBER_PREFERENCES': ('defaults', 'rememberPreferences'),
}


def build_runtime(saved, env):
    runtime = deepcopy(saved)
    sources = runtime.get('sources')
    if not isinstance(sources, list) or not sources:
        raise ValueError('Expected at least one configured source')
    managed = {}

    def assign(target, section, key, value, variable):
        managed[f'{section}.{key}'] = 'FOLDERFRAME_' + variable
        if value is None:
            target.pop(key, None)
        else:
            target[key] = value

    for variable, (section, key) in ENV.items():
        value = env.get('FOLDERFRAME_' + variable)
        if value:
            if key in FLAGS:
                value = value == 'true'
            elif key in ('interval', 'refreshInterval'):
                value = int(value)
            assign(runtime.setdefault(section, {}), section, key, value, variable)

    thumbs = env.get('FOLDERFRAME_THUMBNAILS', 'true') == 'true'
    manifest = env.get('FOLDERFRAME_MANIFEST', 'true') == 'true'
    refresh = env.get('FOLDERFRAME_MANUAL_REFRESH', 'true') == 'true'
    for index, source in enumerate(sources):
        section = 'sources.' + source['id']
        if not index and env.get('FOLDERFRAME_SOURCE_LABEL'):
            assign(source, section, 'label', env['FOLDERFRAME_SOURCE_LABEL'], 'SOURCE_LABEL')
        mounted = source['path'].startswith('photos/')
        if mounted:
            preview = 'thumbnails/' + source['path'][7:] if thumbs else None
            assign(source, section, 'thumbnailPath', preview, 'THUMBNAILS')
            assign(source, section, 'manifestPath', 'folderframe-data/library.json' if manifest else None, 'MANIFEST')
        if mounted or not (manifest and refresh):
            assign(source, section, 'refreshPath', 'folderframe-api/refresh' if manifest and refresh else None,
                   'MANUAL_REFRESH' if manifest else 'MANIFEST')
        if mounted or not (thumbs or manifest):
            assign(source, section, 'workerStatusPath', 'folderframe-data/worker-status.json' if thumbs or manifest else None,
                   'THUMBNAILS' if thumbs else 'MANIFEST')
    return runtime, managed


def valid(key, value, ids):
    if key in FLAGS or key in ('scanCache', 'hideLivePhotoCompanions'):
        return type(value) is bool
    if key in CHOICES:
        return value in CHOICES[key]
    if key == 'interval':
        return type(value) is int and value in (3, 5, 10, 15, 30, 60, 300, 900, 3600)
    if key == 'refreshInterval':
        return type(value) is int and 1 <= value <= 86400
    if key == 'minVideoDurationSeconds':
        return type(value) in (int, float) and 0 <= value <= sys.float_info.max and math.isfinite(value)
    if key == 'discoveryMode':
        return value in ('directory', 'auto', 'manifest')
    if not isinstance(value, str) or re.search(r'[\x00-\x1f\ud800-\udfff]', value):
        return False
    if key == 'label':
        return bool(value.strip())
    if key == 'source':
        return value in ids
    return key == 'album' and '\\' not in value and not {'.', '..'}.intersection(value.split('/'))


def valid_manifest_index(index):
    """Mirror the gallery's version 1 index and root listing checks before a save."""
    if (not isinstance(index, dict) or type(index.get('version')) not in (int, float)
            or index['version'] != 1 or not isinstance(index.get('chunks'), dict)):
        return False
    root = index.get('root')
    if (not isinstance(root, dict) or root.get('path') != ''
            or not isinstance(root.get('folders'), list) or not isinstance(root.get('files'), list)):
        return False
    for name in root['folders']:
        if not isinstance(name, str) or name in ('', '.', '..') or INVALID_MANIFEST_NAME.search(name):
            return False
    for entry in root['files']:
        path = entry.get('path') if isinstance(entry, dict) else None
        if not isinstance(path, str):
            return False
        # The gallery drops empty path segments. Each root file must have no parent.
        name = path.strip('/')
        if INVALID_MANIFEST_NAME.search(name) or not MEDIA_SUFFIX.search(name):
            return False
    return True


class Conflict(Exception):
    pass


def apply_changes(saved, managed, changes):
    sources = {'sources.' + source['id']: source for source in saved['sources']}
    ids = {source['id'] for source in saved['sources']}
    if not isinstance(changes, dict) or not changes:
        raise ValueError('Expected configuration changes')
    for section, fields in changes.items():
        if section in sources:
            target, allowed = sources[section], LIBRARY
        elif section in ('defaults', 'index', 'embed'):
            target, allowed = saved.setdefault(section, {}), SETTINGS
        else:
            raise ValueError('Unknown configuration section')
        if not isinstance(fields, dict) or not fields:
            raise ValueError('Expected fields')
        for key, value in fields.items():
            if key not in allowed:
                raise ValueError('Unknown configuration field')
            if f'{section}.{key}' in managed:
                raise PermissionError('Managed by deployment')
            if value is None and key != 'label':
                target.pop(key, None)
            elif valid(key, value, ids):
                target[key] = value
            else:
                raise ValueError('Invalid value for ' + key)


def encode(data):
    return (json.dumps(data, indent=2, allow_nan=False) + '\n').encode()


def editor_response(state):
    # Generated paths can replace private values. Only expose editable saved
    # fields plus the same effective config already served by the web server.
    saved = state['saved']
    fields = {section: {k: v for k, v in saved[section].items() if k in SETTINGS}
              for section in ('defaults', 'index', 'embed') if section in saved}
    fields['sources'] = [{k: v for k, v in source.items() if k in LIBRARY or k == 'id'}
                         for source in saved['sources']]
    return {**state, 'saved': fields}


@contextmanager
def staged(path, content):
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    name = Path(temp.name)
    try:
        with temp:
            temp.write(content)
            temp.flush()
            os.fsync(temp.fileno())
        if path.exists():
            stat = path.stat()
            if hasattr(os, 'chown') and (stat.st_uid, stat.st_gid) != (os.geteuid(), os.getegid()):
                os.chown(name, stat.st_uid, stat.st_gid)
            name.chmod(stat.st_mode & 0o777)
        else:
            name.chmod(0o644)
        if name.read_bytes() != content:
            raise OSError('Could not verify staged configuration')
        yield name
    finally:
        name.unlink(missing_ok=True)


class ConfigEditor:
    def __init__(self, persistent='/config/folderframe.config.json',
                 runtime='/run/folderframe/folderframe.config.json', env=None):
        self.persistent, self.runtime = Path(persistent), Path(runtime)
        self.env = os.environ if env is None else env

    def available(self):
        if self.env.get('FOLDERFRAME_CONFIG_EDITOR') != 'true':
            return False
        try:
            for path in (self.persistent, self.runtime):
                if path.is_symlink() or not path.is_file():
                    return False
                for item in (path, path.parent):
                    if not item.stat().st_mode & 0o222 or not os.access(item, os.W_OK):
                        return False
            return True
        except OSError:
            return False

    def snapshot(self, raw):
        saved = json.loads(raw)
        runtime, managed = build_runtime(saved, self.env)
        revision = sha256(raw + encode(runtime) + encode(managed)).hexdigest()
        return {'saved': saved, 'runtime': runtime, 'managed': managed, 'revision': revision}

    def request(self, body=None):
        if not self.available():
            raise PermissionError('Deployment editing unavailable')
        with locked(self.persistent):
            if not self.available():
                raise PermissionError('Deployment editing unavailable')
            original = self.persistent.read_bytes()
            state = self.snapshot(original)
            if body is None:
                return editor_response(state)
            data = json.loads(body.decode('utf-8'))
            if not isinstance(data, dict) or set(data) != {'revision', 'changes'}:
                raise ValueError('Invalid save request')
            if data['revision'] != state['revision']:
                raise Conflict()
            apply_changes(state['saved'], state['managed'], data['changes'])
            content = encode(state['saved'])
            updated = self.snapshot(content)
            for source in updated['runtime']['sources']:
                if source.get('discoveryMode') != 'manifest':
                    continue
                if not source.get('manifestPath'):
                    raise ValueError('Manifest path required')
                changes = data['changes'].get('sources.' + source['id'], {})
                if changes.get('discoveryMode') == 'manifest' and source['path'].startswith('photos/'):
                    path = self.env.get('FOLDERFRAME_MANIFEST_PATH', '/config/folderframe-data/library.json')
                    index = json.loads(Path(path).read_bytes()) if Path(path).is_file() else {}
                    if not valid_manifest_index(index):
                        raise ValueError('Manifest is unavailable')
            result = editor_response(updated)
            # Prepare both replacements and a rollback before touching either file.
            with ExitStack() as stack:
                new = stack.enter_context(staged(self.persistent, content))
                public = stack.enter_context(staged(self.runtime, encode(updated['runtime'])))
                backup = stack.enter_context(staged(self.persistent, original))
                if self.persistent.read_bytes() != original:
                    raise Conflict()
                os.replace(new, self.persistent)
                try:
                    os.replace(public, self.runtime)
                except OSError:
                    os.replace(backup, self.persistent)
                    raise
            return result


if __name__ == '__main__':
    persistent, runtime = map(Path, sys.argv[1:])
    config, _ = build_runtime(json.loads(persistent.read_bytes()), os.environ)
    with staged(runtime, encode(config)) as replacement:
        os.replace(replacement, runtime)
