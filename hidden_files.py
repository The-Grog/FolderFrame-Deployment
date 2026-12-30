"""Versioned, source-relative gallery visibility lists in appdata."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from uuid import uuid4

from config_editor import Conflict, staged
from refresh_control import locked

MAX_BYTES = 8 * 1024 * 1024
MAX_PATHS = 100_000
SOURCE_ID = re.compile(r'[A-Za-z0-9_-]+')
INVALID_PATH = re.compile(r'[\\\x00-\x1f\x7f\ud800-\udfff]|^[A-Za-z]:/')


class InvalidHiddenFile(ValueError):
    """An existing list must be repaired before editing."""


def paths(values):
    if not isinstance(values, list) or len(values) > MAX_PATHS:
        raise ValueError('Invalid hidden path list')
    result = {}
    for value in values:
        if (not isinstance(value, str) or INVALID_PATH.search(value)
                or any(not part or part in ('.', '..') for part in value.split('/'))
                or len(value.encode('utf-8')) > 4096):
            raise ValueError('Expected a valid library-relative path')
        result[value] = None
    return list(result)


def typed_paths(record):
    if not isinstance(record, dict) or set(record) != {'files', 'folders'}:
        raise ValueError('Expected separate hidden file and folder arrays')
    return paths(record['files']) + [folder + '/' for folder in paths(record['folders'])]


def item_paths(values):
    if not isinstance(values, list) or len(values) > MAX_PATHS:
        raise ValueError('Invalid hidden path actions')
    files, folders = [], []
    for value in values:
        if isinstance(value, str) and value.endswith('/'):
            folders.append(value[:-1])
        else:
            files.append(value)
    return typed_paths({'files': files, 'folders': folders})


def typed_list(items):
    return {
        'files': [path for path in items if not path.endswith('/')],
        'folders': [path[:-1] for path in items if path.endswith('/')],
    }


class HiddenFiles:
    def __init__(self, editor):
        self.editor = editor
        self.path = editor.persistent.with_name('folderframe.hidden.json')

    def available(self):
        if not self.editor.available() or not os.access(self.path.parent, os.W_OK):
            return False
        if self.path.is_symlink() or (self.path.exists() and (
                not self.path.is_file() or not self.path.stat().st_mode & 0o222 or not os.access(self.path, os.W_OK))):
            return False
        return bool(self.path.parent.stat().st_mode & 0o222)

    def snapshot(self):
        if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
            raise InvalidHiddenFile('Invalid hidden file in appdata')
        try:
            with self.path.open('rb') as stream:
                raw = stream.read(MAX_BYTES + 1)
        except FileNotFoundError:
            return None, {'version': 1, 'sources': {}}
        try:
            if len(raw) > MAX_BYTES:
                raise ValueError()
            document = json.loads(raw)
            if (not isinstance(document, dict) or type(document.get('version')) is not int
                    or document['version'] != 1 or not isinstance(document.get('sources'), dict)):
                raise ValueError()
            sources = {}
            for source, files in document['sources'].items():
                if not SOURCE_ID.fullmatch(source):
                    raise ValueError()
                sources[source] = typed_list(typed_paths(files))
            if sum(len(items['files']) + len(items['folders']) for items in sources.values()) > MAX_PATHS:
                raise ValueError()
            return raw, {'version': 1, 'sources': sources}
        except (ValueError, RecursionError) as error:
            raise InvalidHiddenFile('folderframe.hidden.json is invalid or unsupported. Repair it before editing.') from error

    @staticmethod
    def response(raw, document):
        return {**document, 'revision': sha256(raw if raw is not None else b'').hexdigest()}

    def request(self, body=None, *, public=False):
        if public:
            return self.snapshot()[1]
        if not self.available():
            raise PermissionError('Shared hidden file editing is unavailable')
        if body is None:
            return self.response(*self.snapshot())
        payload = json.loads(body)
        if not isinstance(payload, dict) or set(payload) != {'revision', 'changes'}:
            raise ValueError('Expected a revision and hidden file changes')
        if not isinstance(payload['changes'], dict) or not payload['changes']:
            raise ValueError('Expected source changes')
        # The editor lock protects both permission changes and hidden list writes.
        with locked(self.editor.persistent):
            if not self.available():
                raise PermissionError('Shared hidden file editing is unavailable')
            raw, document = self.snapshot()
            if self.response(raw, document)['revision'] != payload['revision']:
                raise Conflict()
            config = json.loads(self.editor.persistent.read_bytes())
            allowed = {source['id'] for source in config['sources'] if source.get('allowHide') is True}
            lists = document['sources']
            added = {}
            changed = False
            for source, edits in payload['changes'].items():
                if source not in allowed:
                    raise PermissionError('Hiding is disabled for this library')
                if not isinstance(edits, dict) or not edits or set(edits) - {'add', 'remove'}:
                    raise ValueError('Expected add and remove actions')
                add, remove = item_paths(edits.get('add', [])), set(item_paths(edits.get('remove', [])))
                if remove.intersection(add):
                    raise ValueError('Conflicting hidden path actions')
                current = typed_paths(lists[source]) if source in lists else []
                existing = set(current)
                created = [path for path in add if path not in existing]
                if not created and existing.isdisjoint(remove):
                    continue
                changed = True
                if created:
                    added[source] = created
                merged = {path: None for path in current if path not in remove}
                merged.update(dict.fromkeys(add))
                if merged:
                    lists[source] = typed_list(merged)
                else:
                    lists.pop(source, None)
            if sum(len(items['files']) + len(items['folders']) for items in lists.values()) > MAX_PATHS:
                raise ValueError('Too many hidden paths')
            if not changed:
                return {**self.response(raw, document), 'added': {}}
            # A remove/re-add must not revive a revision held by a pending Undo.
            stored = {**document, 'revision': uuid4().hex}
            content = (json.dumps(stored, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
            if len(content) > MAX_BYTES:
                raise ValueError('Hidden list is too large')
            with staged(self.path, content) as candidate:
                if self.snapshot()[0] != raw:
                    raise Conflict()
                os.replace(candidate, self.path)
            return {**self.response(content, document), 'added': added}
