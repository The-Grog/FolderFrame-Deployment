import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config_editor import ConfigEditor, Conflict, build_runtime
from hidden_files import HiddenFiles, InvalidHiddenFile
from transcode_service import TranscodeService


class HiddenFilesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        directory = Path(temp.name)
        self.config = directory / 'folderframe.config.json'
        self.runtime = directory / 'runtime.json'
        self.original = directory / 'original.jpg'
        self.original.write_bytes(b'untouched original')
        self.env = {'FOLDERFRAME_CONFIG_EDITOR': 'true'}
        data = {'sources': [
            {'id': 'photos', 'path': 'photos/', 'label': 'Photos', 'allowHide': True},
            {'id': 'archive', 'path': 'photos/Archive/', 'label': 'Archive', 'allowHide': True},
            {'id': 'locked', 'path': 'photos/Locked/', 'label': 'Locked'}
        ]}
        self.config.write_text(json.dumps(data), encoding='utf-8')
        self.runtime.write_text(json.dumps(build_runtime(data, self.env)[0]), encoding='utf-8')
        self.api = TranscodeService(enabled=False, refresh_enabled=False)
        self.api.editor = ConfigEditor(self.config, self.runtime, self.env)
        self.hidden = HiddenFiles(self.api.editor)
        self.server = await asyncio.start_server(self.api.handle, '127.0.0.1', 0)

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()
        await self.api.close()

    async def request(self, data=None, status=200, route='hidden-files', origin='http://localhost'):
        reader, writer = await asyncio.open_connection('127.0.0.1', self.server.sockets[0].getsockname()[1])
        method = 'POST' if data is not None else 'GET'
        raw = json.dumps(data).encode() if data is not None else b''
        writer.write((f'{method} /folderframe-api/{route} HTTP/1.1\r\nHost: localhost\r\nOrigin: {origin}\r\n'
                      f'Content-Type: application/json\r\nContent-Length: {len(raw)}\r\n\r\n').encode() + raw)
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        head, payload = response.split(b'\r\n\r\n')
        self.assertEqual(int(head.split()[1]), status, response)
        return json.loads(payload)

    async def test_typed_paths_add_remove_preserve_other_libraries_and_public_reads(self):
        self.assertEqual(await self.request(route='hidden-files/public'), {'version': 1, 'sources': {}})
        self.assertTrue((await self.request(route='capabilities'))['hiddenFiles'])
        original_config = self.config.read_bytes(), self.runtime.read_bytes()
        first = await self.request()
        saved = await self.request({'revision': first['revision'], 'changes': {
            'photos': {'add': ['Vacation/', 'Vacation/Outtakes/', 'Vacation/100% #é.jpg', 'Vacation/100% #é.jpg']},
            'archive': {'add': ['Screenshots/']},
        }})
        expected = {
            'photos': {'files': ['Vacation/100% #é.jpg'], 'folders': ['Vacation', 'Vacation/Outtakes']},
            'archive': {'files': [], 'folders': ['Screenshots']}
        }
        self.assertEqual(saved['sources'], expected)
        self.assertEqual(HiddenFiles(self.api.editor).request(public=True)['sources'], expected)
        await self.request({'revision': first['revision'], 'changes': {'photos': {'remove': ['Vacation/']}}}, 409)
        removed = await self.request({'revision': saved['revision'], 'changes': {'photos': {'remove': ['Vacation/']}}})
        self.assertEqual(removed['sources']['photos'], {
            'files': ['Vacation/100% #é.jpg'], 'folders': ['Vacation/Outtakes']
        })
        self.assertEqual(removed['sources']['archive'], expected['archive'])
        self.assertEqual((self.config.read_bytes(), self.runtime.read_bytes()), original_config)
        self.assertEqual(self.original.read_bytes(), b'untouched original')
        self.env['FOLDERFRAME_CONFIG_EDITOR'] = 'false'
        self.assertFalse((await self.request(route='capabilities'))['hiddenFiles'])
        await self.request(status=403)
        self.assertEqual((await self.request(route='hidden-files/public'))['sources'], removed['sources'])

    async def test_duplicate_hide_does_not_create_undo_and_later_edits_invalidate_undo(self):
        async def edit(revision, action, items, status=200):
            return await self.request({'revision': revision, 'changes': {'photos': {action: items}}}, status)

        initial = (await self.request())['revision']
        created = await edit(initial, 'add', ['A.jpg', 'Vacation/'])
        self.assertEqual(created['added'], {'photos': ['A.jpg', 'Vacation/']})
        raw = self.hidden.path.read_bytes()
        with patch('hidden_files.os.replace', side_effect=AssertionError('Duplicate add must not write')):
            duplicate = await edit(created['revision'], 'add', ['A.jpg'])
        self.assertEqual(duplicate['added'], {})
        self.assertEqual(duplicate['revision'], created['revision'])
        self.assertEqual(self.hidden.path.read_bytes(), raw)

        removed = await edit(created['revision'], 'remove', ['A.jpg', 'Vacation/'])
        readded = await edit(removed['revision'], 'add', ['A.jpg', 'Vacation/'])
        self.assertEqual(readded['sources'], created['sources'])
        self.assertNotEqual(readded['revision'], created['revision'])
        await edit(created['revision'], 'remove', ['A.jpg'], status=409)
        self.assertEqual((await self.request(route='hidden-files/public'))['sources'], created['sources'])

    async def test_bad_paths_permissions_malformed_and_failed_replace(self):
        revision = (await self.request())['revision']
        def change(path, source='photos'):
            return {'revision': revision, 'changes': {source: {'add': [path]}}}
        for invalid in ('/', '/etc', '../a/', 'A/../b', 'C:/absolute/', 'A\\b', 'A//', 'A/\ud800.jpg'):
            with self.subTest(invalid=invalid):
                await self.request(change(invalid), 400)
        await self.request(change('file.jpg', 'locked'), 403)
        await self.request(change('file.jpg'), 403, origin='https://elsewhere.example')
        self.assertFalse(self.hidden.path.exists())
        with patch('hidden_files.os.replace', side_effect=OSError('simulated failed write')):
            await self.request(change('Folder/'), 500)
        self.assertFalse(self.hidden.path.exists())
        await self.request(change('Folder/'))
        self.hidden.path.chmod(0o444)
        self.addCleanup(self.hidden.path.chmod, 0o644)
        self.assertFalse((await self.request(route='capabilities'))['hiddenFiles'])
        await self.request(change('file.jpg'), 403)
        self.assertTrue((await self.request(route='hidden-files/public'))['sources'])
        self.hidden.path.chmod(0o644)
        for bad in (b'', b'{"version":2}', b'{"version":1,"sources":{"photos":["old"]}}'):
            self.hidden.path.write_bytes(bad)
            await self.request(status=422, route='hidden-files/public')
            await self.request(change('file.jpg'), 422)
            self.assertEqual(self.hidden.path.read_bytes(), bad)
        with self.assertRaises(InvalidHiddenFile):
            self.hidden.snapshot()

    def test_concurrent_edits_conflict_without_losing_unrelated_sources(self):
        revision = self.hidden.request()['revision']
        def update(source):
            try:
                return self.hidden.request(json.dumps({'revision': revision,
                    'changes': {source: {'add': ['Folder/']}}}).encode())
            except Conflict:
                return None
        with ThreadPoolExecutor(2) as workers:
            results = list(workers.map(update, ['photos', 'archive']))
        self.assertEqual(sum(result is not None for result in results), 1)
        visible = self.hidden.request()
        self.assertEqual(len(visible['sources']), 1)
        self.assertEqual(next(iter(visible['sources'].values())), {'files': [], 'folders': ['Folder']})


if __name__ == '__main__':
    unittest.main()
