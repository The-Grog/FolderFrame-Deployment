import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import SplitResult

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config_editor import ConfigEditor, build_runtime, url_origin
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

    async def test_blurred_background_settings_save_and_validate_across_profiles(self):
        initial = await self.request()
        changes = {'defaults': {'blurredBackground': 'photos'}, 'index': {'blurredBackground': 'off'},
                   'embed': {'blurredBackground': 'all'}}
        state = await self.request({'revision': initial['revision'], 'changes': changes})
        for scope, fields in changes.items():
            self.assertEqual(state['saved'][scope]['blurredBackground'], fields['blurredBackground'])
            self.assertEqual(state['runtime'][scope]['blurredBackground'], fields['blurredBackground'])
        before = self.saved.read_bytes(), self.public.read_bytes()
        for invalid in ('on', True, [], 1):
            await self.request({'revision': state['revision'],
                                'changes': {'embed': {'blurredBackground': invalid}}}, 400)
        self.assertEqual((self.saved.read_bytes(), self.public.read_bytes()), before)
        restored = await self.request({'revision': state['revision'],
                                       'changes': {'embed': {'blurredBackground': None}}})
        self.assertNotIn('blurredBackground', restored['runtime']['embed'])
        self.assertEqual(restored['runtime']['defaults']['blurredBackground'], 'photos')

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

    async def test_video_duration_ranges_validate_partial_edits_and_survive_restart(self):
        revision = (await self.request())['revision']
        first = await self.request({'revision': revision, 'changes': {
            'sources.main': {'minVideoDurationSeconds': 5.25, 'maxVideoDurationSeconds': 120.5},
            'sources.two': {'maxVideoDurationSeconds': 3.5}}})
        self.assertEqual(first['runtime']['sources'][0]['maxVideoDurationSeconds'], 120.5)
        self.assertEqual(first['saved']['sources'][0]['minVideoDurationSeconds'], 5.25)
        self.assertEqual(first['runtime']['sources'][1]['maxVideoDurationSeconds'], 3.5)
        self.assertNotIn('maxVideoDurationSeconds', first['runtime']['sources'][2])
        original = self.saved.read_bytes(), self.public.read_bytes()
        for changes in (
            {'maxVideoDurationSeconds': 5.24}, {'minVideoDurationSeconds': 120.51},
            {'minVideoDurationSeconds': 9, 'maxVideoDurationSeconds': 8},
            *({'maxVideoDurationSeconds': value} for value in (-1, True, '120', float('inf'), float('nan'))),
        ):
            with self.subTest(changes=changes):
                response = await self.request({'revision': first['revision'],
                                               'changes': {'sources.main': changes}}, 400)
                if changes == {'maxVideoDurationSeconds': 5.24}:
                    self.assertIn('Minimum video length', response['error'])
                self.assertEqual((self.saved.read_bytes(), self.public.read_bytes()), original)
        equal = await self.request({'revision': first['revision'], 'changes': {
            'sources.main': {'maxVideoDurationSeconds': 5.25}}})
        self.assertEqual(equal['runtime']['sources'][0]['maxVideoDurationSeconds'], 5.25)
        disabled = await self.request({'revision': equal['revision'], 'changes': {
            'sources.main': {'maxVideoDurationSeconds': 0},
            'sources.two': {'maxVideoDurationSeconds': None}}})
        self.assertNotIn('maxVideoDurationSeconds', disabled['saved']['sources'][1])
        self.assertEqual(disabled['runtime']['sources'][0]['maxVideoDurationSeconds'], 0)
        restarted, _ = build_runtime(json.loads(self.saved.read_text()), self.env)
        self.assertEqual(restarted, disabled['runtime'])
        self.assertEqual(restarted['sources'][0]['minVideoDurationSeconds'], 5.25)
        self.assertEqual(restarted['sources'][0]['extra'], 42)
        self.assertEqual(restarted['defaults']['interval'], 5)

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
        folder = root['folders'][0]
        root['folders'].append('@eaDir')
        valid = {'version': 1, 'root': root, 'chunks': {folder: {'file': 'library.d/trip.json'}}}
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
        invalid.extend({'chunks': {folder: descriptor}} for descriptor in [
            None, [], {}, {'file': 42}, {'file': ''}, {'file': ' '}, {'file': '../outside.json'},
            {'file': '%2e%2e/outside.json'}, {'file': 'https://other.example/trip.json'}, {'file': ' //other.example/trip.json'},
            {'file': 'library.d/'}, {'file': 'trip.json?x'}, {'file': 'trip.json#x'},
            {'file': 'bad\ud800.json'}, {'file': 'library.d\\trip.json'}
        ])
        invalid.append({'chunks': {'Other': {'file': 'library.d/other.json'}}})
        invalid.extend({'root': {**root, **change}} for change in bad_records)
        for bad in invalid:
            with self.subTest(bad=bad):
                manifest.write_text(json.dumps({**valid, **bad}))
                await self.request(body, 400)
                self.assertEqual((self.saved.read_bytes(), self.public.read_bytes()), original)
        manifest.write_text(json.dumps(valid))
        updated = await self.request(body)
        self.assertEqual(updated['runtime']['sources'][0]['discoveryMode'], 'manifest')

    async def test_chunk_urls_use_public_manifest_origin_and_path(self):
        host = 'gallery.example:8443'
        origin = 'https://' + host
        self.api.public_origin = origin
        index_url = origin + '/folderframe-data/library.json'
        accepted = ['library.d/trip.json', 'library.d/../trip.json', 'library.d/100%25.json',
                    '/folderframe-data/library.d/trip.json', origin + '/folderframe-data/library.d/trip.json',
                    origin + '/folderframe-data/old/../library.d/trip.json']
        rejected = ['library.json', './library.json', 'library.d/../library.json', '%6cibrary.json',
                    '/folderframe-data/library.json', index_url, 'library.d/%2e%2e/library.json',
                    origin + '/folderframe-data/library.d/../library.json',
                    origin + '/folderframe-data/../outside.json', '//' + host + '/folderframe-data/%2e%2e/outside.json',
                    'https://gallery.example/folderframe-data/trip.json', 'http://' + host + '/folderframe-data/trip.json',
                    'https://user@' + host + '/folderframe-data/trip.json', '/folderframe-data-other/trip.json',
                    'bad%2Fname.json', 'bad%5Cname.json', 'bad%.json']
        # Empty segments count when '..' removes its predecessor, for every URL form.
        for prefix in ('', '/folderframe-data/', '//' + host + '/folderframe-data/', origin + '/folderframe-data/'):
            accepted.extend([prefix + 'sub//../library.json', prefix + 'sub//%2e%2e/library.json'])
            rejected.extend([prefix + 'sub//../../library.json', prefix + 'sub/..//library.json'])
        rejected.extend(['///folderframe-data/trip.json', '////folderframe-data/trip.json',
                         'https:///folderframe-data/trip.json'])
        accepted.append('///' + host + '/folderframe-data/trip.json')
        await self.check_chunk_urls(host, origin, accepted, rejected)

    def test_ipv6_authority_validation_does_not_rely_on_urlsplit_rejecting_junk(self):
        # Some Python versions return a hostname even with text outside the brackets.
        for authority in ('[::1]junk:8080', 'prefix[::1]:8080', '[::1%25eth0]:8080'):
            with self.subTest(authority=authority), self.assertRaises(ValueError):
                url_origin(SplitResult('http', authority, '/', '', ''))

    async def test_ipv6_chunk_authority_must_be_complete_and_match_the_origin(self):
        host = '[::1]:8080'
        origin = 'http://' + host
        path = '/folderframe-data/trip.json'
        accepted = [origin + path, 'http://[0:0:0:0:0:0:0:1]:8080' + path, '//[::0001]:8080' + path]
        rejected = ['http://[::1]junk:8080' + path, '//prefix[::1]:8080' + path,
                    'http://[::1]:8080junk' + path, 'http://[::1%25eth0]:8080' + path,
                    'http://[::2]:8080' + path, 'http://[::1]:8081' + path,
                    'http://[::1]' + path, 'https://[::1]:8080' + path,
                    'http://[0:0:0:0:0:0:0:1]:8080/folderframe-data/library.json']
        await self.check_chunk_urls(host, origin, accepted, rejected)

    async def check_chunk_urls(self, host, origin, accepted, rejected):
        manifest = self.saved.parent / 'library.json'
        self.env['FOLDERFRAME_MANIFEST_PATH'] = str(manifest)
        original = self.saved.read_bytes(), self.public.read_bytes()
        body = {'revision': (await self.request())['revision'],
                'changes': {'sources.main': {'discoveryMode': 'manifest'}}}
        for file in accepted + rejected:
            with self.subTest(file=file):
                self.saved.write_bytes(original[0])
                self.public.write_bytes(original[1])
                manifest.write_text(json.dumps({'version': 1, 'root': {'path': '', 'folders': ['Trip'], 'files': []},
                                                'chunks': {'Trip': {'file': file}}}))
                await self.request(body, 200 if file in accepted else 400, origin=origin, host=host)
                if file in rejected:
                    self.assertEqual((self.saved.read_bytes(), self.public.read_bytes()), original)
                else:
                    for path in (self.saved, self.public):
                        self.assertEqual(json.loads(path.read_text())['sources'][0]['discoveryMode'], 'manifest')

    async def test_manifest_only_survives_disabling_and_reenabling_generation(self):
        mounted = self.config['sources'][0]
        mounted['discoveryMode'] = 'manifest'
        self.config['sources'][2].update(manifestPath='external.json', discoveryMode='manifest')
        self.saved.write_text(json.dumps(self.config))
        self.env['FOLDERFRAME_MANIFEST'] = 'false'
        self.public.write_text(json.dumps(build_runtime(self.config, self.env)[0]))
        state = await self.request()
        local, other, external = state['runtime']['sources']
        self.assertEqual(local['discoveryMode'], 'directory')
        self.assertNotIn('manifestPath', local)
        self.assertNotIn('discoveryMode', other)
        self.assertEqual(external['discoveryMode'], 'manifest')
        self.assertEqual(external['manifestPath'], 'external.json')
        self.assertEqual(state['managed']['sources.main.discoveryMode'], 'FOLDERFRAME_MANIFEST')
        self.assertEqual(state['saved']['sources'][0]['discoveryMode'], 'manifest')
        await self.request({'revision': state['revision'],
                            'changes': {'sources.main': {'discoveryMode': 'auto'}}}, 403)
        await self.request({'revision': state['revision'],
                            'changes': {'sources.two': {'discoveryMode': 'manifest'}}}, 400)
        await self.request({'revision': state['revision'], 'changes': {'defaults': {'interval': 10}}})
        self.assertEqual(json.loads(self.public.read_text())['sources'][0]['discoveryMode'], 'directory')
        self.assertEqual(json.loads(self.saved.read_text())['sources'][0], mounted)
        self.env['FOLDERFRAME_MANIFEST'] = 'true'
        restored = await self.request()
        self.assertEqual(restored['runtime']['sources'][0]['discoveryMode'], 'manifest')
        self.assertEqual(restored['runtime']['sources'][0]['manifestPath'], 'folderframe-data/library.json')
        self.assertNotIn('sources.main.discoveryMode', restored['managed'])
        self.assertEqual(restored['runtime']['defaults']['interval'], 10)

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
