import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config_editor import ConfigEditor, build_runtime
from transcode_service import TranscodeService


class EditorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.saved = Path(temp.name) / 'persistent.json'
        self.public = Path(temp.name) / 'runtime.json'
        self.env = {'FOLDERFRAME_CONFIG_EDITOR': 'true'}
        self.config = {'sources': [
            {'id': 'main', 'path': 'photos/', 'label': 'Library', 'extra': 42},
            {'id': 'two', 'path': 'photos/Two/', 'label': 'Second'},
            {'id': 'ext', 'path': 'https://example.org/', 'label': 'Other', 'thumbnailPath': 'cache/'}
        ], 'defaults': {'interval': 5}, 'index': {'shuffle': False}}
        self.saved.write_text(json.dumps(self.config))
        self.public.write_text(json.dumps(build_runtime(self.config, self.env)[0]))
        self.api = TranscodeService(enabled=False, refresh_enabled=False)
        self.api.editor = ConfigEditor(self.saved, self.public, self.env)
        self.server = await asyncio.start_server(self.api.handle, '127.0.0.1', 0)

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        await self.api.close()

    async def request(self, body=None, status=200, origin='http://localhost', route='config',
                      mime='application/json', host='localhost'):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.server.sockets[0].getsockname()[1])
        method = 'GET' if body is None else 'POST'
        raw = b'' if body is None else json.dumps(body).encode()
        writer.write((f'{method} /folderframe-api/{route} HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\n'
                      f'Content-Type: {mime}\r\nContent-Length: {len(raw)}\r\n\r\n').encode() + raw)
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        head, payload = response.split(b'\r\n\r\n')
        self.assertEqual(int(head.split()[1]), status, response)
        return json.loads(payload)

    async def test_capability_and_write_gate(self):
        self.assertTrue((await self.request(route='capabilities'))['configEditor'])
        revision = (await self.request())['revision']
        body = {'revision': revision, 'changes': {'defaults': {'interval': 10}}}
        for switch in (None, 'false', 'true'):
            self.env.clear()
            if switch:
                self.env['FOLDERFRAME_CONFIG_EDITOR'] = switch
            if switch == 'true':
                self.saved.chmod(0o444)
                self.addCleanup(self.saved.chmod, 0o644)
            self.assertFalse((await self.request(route='capabilities'))['configEditor'])
            await self.request(status=403)
            await self.request(body, 403)
        self.assertEqual(json.loads(self.saved.read_text()), self.config)

    async def test_profiles_and_generated_fields(self):
        original = await self.request()
        body = {'revision': original['revision'], 'changes': {
            'defaults': {'interval': 10}, 'embed': {'interval': 30},
            'sources.two': {'minVideoDurationSeconds': 0.5, 'hideLivePhotoCompanions': True}}}
        state = await self.request(body)
        await self.request(body, 409)
        self.assertEqual(json.loads(self.public.read_text()), state['runtime'])
        self.assertEqual(state['saved']['sources'][0], {'id': 'main', 'label': 'Library'})
        self.assertEqual(json.loads(self.saved.read_text())['sources'][0], self.config['sources'][0])
        self.assertEqual(state['runtime']['sources'][1]['thumbnailPath'], 'thumbnails/Two/')
        self.assertEqual(state['runtime']['sources'][2]['thumbnailPath'], 'cache/')
        self.assertEqual(state['runtime']['embed']['interval'], 30)
        self.env.update(FOLDERFRAME_SLIDESHOW_INTERVAL='15', FOLDERFRAME_SOURCE_LABEL='Managed')
        state = await self.request()
        self.assertEqual(state['managed']['defaults.interval'], 'FOLDERFRAME_SLIDESHOW_INTERVAL')
        self.assertEqual(state['runtime']['defaults']['interval'], 15)
        for section, key, value in [('defaults', 'interval', 10), ('sources.main', 'label', 'Edit')]:
            await self.request({'revision': state['revision'], 'changes': {section: {key: value}}}, 403)
        updated = await self.request({'revision': state['revision'], 'changes': {
            'embed': {'interval': None}, 'sources.two': {'label': 'New', 'minVideoDurationSeconds': 0}}})
        self.assertNotIn('interval', updated['runtime']['embed'])
        self.assertEqual(updated['runtime']['sources'][1]['label'], 'New')
        runtime, _ = build_runtime(json.loads(self.saved.read_text()), {})
        self.assertEqual(runtime['defaults']['interval'], 10)
        self.assertEqual(runtime['index'], {'shuffle': False})
        self.assertEqual(runtime['sources'][0]['label'], 'Library')

    async def test_public_origin_requires_matching_host_and_origin(self):
        host = 'photos.example.org:8443'
        origin = 'https://' + host
        self.api.public_origin = origin
        revision = (await self.request())['revision']
        body = {'revision': revision, 'changes': {'defaults': {'interval': 10}}}
        await self.request(body, 403, host='localhost', origin=origin)
        await self.request(body, 403, host=host, origin='https://photos.example.org')
        await self.request(body, 403, host=host, origin='http://' + host)
        await self.request(body, 403)
        self.assertEqual(json.loads(self.saved.read_text()), self.config)
        await self.request(body, host=host, origin=origin)
        self.assertEqual(json.loads(self.saved.read_text())['defaults']['interval'], 10)

    def test_invalid_public_origins_are_rejected(self):
        for value in ('http://photos.example.org', 'https://user@photos.example.org',
                      'https://photos.example.org/', 'https://photos.example.org:443',
                      'https://photos.example.org:65536', 'https://photos.example.org?x'):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'FOLDERFRAME_PUBLIC_ORIGIN'):
                TranscodeService(origin=value)

    async def test_rejects_cross_origin_invalid_and_concurrent_changes(self):
        revision = (await self.request())['revision']
        body = {'revision': revision, 'changes': {'index': {'sort': 'filename-desc'}}}
        await self.request(body, 403, origin='https://example.org')
        await self.request(body, 415, mime='text/plain')
        for section, key, value in [
            ('sources.main', 'path', 'other/'), ('sources.two', 'minVideoDurationSeconds', -1),
            ('sources.main', 'discoveryMode', 'manifest'), ('index', 'album', '../X'),
            ('index', 'source', 'unknown'), ('embed', 'interval', 7), ('defaults', 'refreshInterval', True),
            ('index', 'refreshInterval', 86401), ('index', 'controls', 1), ('unknown', 'sort', 'oldest')
        ]:
            await self.request({'revision': revision, 'changes': {section: {key: value}}}, 400)
        self.assertEqual(json.loads(self.saved.read_text()), self.config)
        self.saved.write_text(json.dumps(self.config, indent=4))
        await self.request(body, 409)

    async def test_failure_publishing_rolls_back(self):
        before = [p.read_bytes() for p in (self.saved, self.public)]
        replace = os.replace

        def fail_public(source, path):
            if path == self.public:
                raise OSError()
            replace(source, path)

        state = await self.request()
        with patch('config_editor.os.replace', side_effect=fail_public):
            await self.request({'revision': state['revision'], 'changes': {'index': {'shuffle': True}}}, 500)
        self.assertEqual([p.read_bytes() for p in (self.saved, self.public)], before)

    async def test_switch_to_manifest_requires_an_available_index(self):
        manifest = self.saved.parent / 'library.json'
        self.env['FOLDERFRAME_MANIFEST_PATH'] = str(manifest)
        body = {'revision': (await self.request())['revision'],
                'changes': {'sources.main': {'discoveryMode': 'manifest'}}}
        await self.request(body, 400)
        manifest.write_text('{}')
        await self.request(body, 400)
        root = {'path': '', 'folders': ['Trip-\U0001f4f7'],
                'files': [{'path': 'photo-\U0001f4f7.JPG'}, {'path': 'live.MOV'}]}
        valid = {'version': 1, 'root': root, 'chunks': {}}
        original = self.saved.read_bytes(), self.public.read_bytes()
        bad_records = [
            {'path': 'Trip'}, {'files': {}}, {'folders': None}, {'folders': ['']},
            {'folders': ['..']}, {'folders': ['a/b']}, {'folders': ['a\\b']},
            {'folders': [None]}, {'folders': ['a\nb']}, {'files': [None]},
            {'files': [{'path': 'nested/photo.jpg'}]}, {'files': [{'path': 'file.txt'}]},
            {'files': [{'path': '../photo.jpg'}]}, {'files': [{'path': 'a\\b.jpg'}]},
            {'files': [{'path': 'bad\ud800.jpg'}]}, {'files': [{'path': 'bad\udfff.jpg'}]},
            {'folders': ['bad\ud800']}, {'folders': ['bad\udfff']}
        ]
        invalid = [{'root': {}}, {'version': True}, {'chunks': []}]
        invalid.extend({'root': {**root, **change}} for change in bad_records)
        for bad in invalid:
            with self.subTest(bad=bad):
                manifest.write_text(json.dumps({**valid, **bad}))
                await self.request(body, 400)
                self.assertEqual((self.saved.read_bytes(), self.public.read_bytes()), original)
        manifest.write_text(json.dumps(valid))
        updated = await self.request(body)
        self.assertEqual(updated['runtime']['sources'][0]['discoveryMode'], 'manifest')

    async def test_restart_and_disable_keep_json_without_exposing_saved_path(self):
        self.config['sources'][0]['manifestPath'] = 'original.json'
        self.saved.write_text(json.dumps(self.config))
        state = await self.request()
        self.assertNotIn('original.json', json.dumps(state))
        await self.request({'revision': state['revision'], 'changes': {'defaults': {'interval': 10}}})
        self.env.clear()
        await self.request(status=403)
        saved = json.loads(self.saved.read_text())
        self.assertEqual(saved['sources'][0]['manifestPath'], 'original.json')
        self.assertEqual(build_runtime(saved, self.env)[0], json.loads(self.public.read_text()))

    def test_disabled_workers(self):
        runtime, _ = build_runtime(self.config, {'FOLDERFRAME_THUMBNAILS': 'false', 'FOLDERFRAME_MANIFEST': 'false'})
        self.assertEqual(runtime, self.config)
