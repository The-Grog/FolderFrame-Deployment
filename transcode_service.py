#!/usr/bin/env python3
"""Optional loopback-only, bounded FFmpeg stdout streaming. No output files."""
import asyncio
import json
import os
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent))
import re
import signal
import stat
from uuid import uuid4
from refresh_control import request as request_refresh, status as refresh_status
from config_editor import ConfigEditor, Conflict, DurationRangeError
from hidden_files import HiddenFiles, InvalidHiddenFile, MAX_BYTES as MAX_HIDDEN_BYTES
from urllib.parse import parse_qs, urlsplit


class RequestError(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message


def open_media(root, name):
    """Resolve beneath the root and open each component without following links.

    The final descriptor is inherited by FFmpeg, preventing path replacement
    between validation and launch. Filenames never become shell commands.
    """
    if not name or len(name.encode('utf-8')) > 4096 or name.startswith('/') or ':' in name or '\\' in name or any(ord(c) < 32 for c in name):
        raise RequestError(400, 'Invalid media path')
    parts = name.split('/')
    if any(part in ('', '.', '..') for part in parts):
        raise RequestError(400, 'Invalid media path')
    try:
        resolved_root = Path(root).resolve(strict=True)
        candidate = (resolved_root / name).resolve(strict=True)
        if not candidate.is_relative_to(resolved_root):
            raise RequestError(403, 'Media path is not allowed')
        parent = os.open(resolved_root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            for part in parts[:-1]:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                os.close(parent)
                parent = child
            fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        finally:
            os.close(parent)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise RequestError(400, 'Media must be a regular file')
        return fd
    except FileNotFoundError:
        raise RequestError(404, 'Media not found') from None
    except (OSError, ValueError, RuntimeError):
        raise RequestError(403, 'Media path is not allowed') from None


def input_format(fd):
    header = os.pread(fd, 64, 0)
    if len(header) >= 8 and header[4:8] in (b'ftyp', b'moov', b'mdat', b'wide', b'free', b'skip'):
        return 'mov'
    if header.startswith(b'\x1a\x45\xdf\xa3'):
        return 'matroska'
    if header.startswith(b'RIFF') and header[8:12] == b'AVI ':
        return 'avi'
    if header.startswith(bytes.fromhex('3026b2758e66cf11a6d900aa0062ce6c')):
        return 'asf'
    if header.startswith(b'\x00\x00\x01\xba'):
        return 'mpeg'
    if header.startswith(b'\x00\x00\x01\xb3'):
        return 'mpegvideo'
    raise RequestError(415, 'Unsupported video container')


def ffmpeg_command(fd, container, threads=2, executable='ffmpeg'):
    # Force a local media demuxer: playlists and alternate input protocols are
    # never interpreted, even if their file extensions look like a video.
    command = [executable, '-hide_banner', '-loglevel', 'error', '-nostdin',
               '-threads', str(threads), '-protocol_whitelist', 'file,pipe', '-f', container]
    if container == 'mov':
        command += ['-enable_drefs', '0', '-use_absolute_path', '0']
    return command + ['-i', f'/proc/self/fd/{fd}', '-map', '0:v:0', '-map', '0:a:0?',
        '-sn', '-dn', '-map_metadata', '-1', '-c:v', 'libx264', '-preset', 'veryfast',
        '-crf', '23', '-pix_fmt', 'yuv420p', '-vf', 'scale=trunc(iw/2)*2:trunc(ih/2)*2',
        '-threads', str(threads), '-g', '48', '-c:a', 'aac', '-b:a', '128k', '-ac', '2',
        '-movflags', '+frag_keyframe+empty_moov+default_base_moof',
        '-frag_duration', '1000000', '-f', 'mp4', 'pipe:1']


async def terminate(process):
    async def discard_output():
        # Keep the pipe flowing while stopping the child. Otherwise a paused
        # StreamReader can keep Process.wait() pending even after SIGKILL.
        if process.stdout is not None:
            while await process.stdout.read(65536):
                pass

    completed = asyncio.gather(process.wait(), discard_output())
    try:
        if process.returncode is None:
            try:
                process.terminate()
            except ProcessLookupError:
                pass
        try:
            await asyncio.wait_for(asyncio.shield(completed), 2)
        except asyncio.TimeoutError:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await asyncio.wait_for(asyncio.shield(completed), 2)
    finally:
        if not completed.done():
            completed.cancel()
        await asyncio.gather(completed, return_exceptions=True)


def public_origin(value):
    """Pin the browser-visible HTTPS origin without trusting client-supplied proxy headers."""
    if not value:
        return ''
    try:
        parsed = urlsplit(value)
        if (parsed.scheme == 'https' and parsed.hostname and parsed.username is None
                and value == 'https://' + parsed.netloc and not parsed.netloc.endswith(':')
                and not re.search(r'[\s\\,]', value) and parsed.port not in (0, 443)):
            return value
    except ValueError:
        pass
    raise ValueError('FOLDERFRAME_PUBLIC_ORIGIN must be https://host with an optional non-default port')


class TranscodeService:
    def __init__(self, root='/media', enabled=True, limit=2, threads=2,
                 startup_timeout=20, stall_timeout=30, executable='ffmpeg',
                 refresh_enabled=True, refresh_path='/config/folderframe-data/refresh-request.json',
                 origin=''):
        self.public_origin = public_origin(origin)
        self.root, self.enabled, self.limit, self.threads = root, enabled, limit, threads
        self.refresh_enabled = refresh_enabled
        self.refresh_path = Path(refresh_path)
        self.editor = ConfigEditor()
        self.startup_timeout, self.stall_timeout = startup_timeout, stall_timeout
        self.executable = executable
        self.active = 0
        self.processes = set()
        self.tasks = set()

    async def reply(self, writer, status, value):
        body = json.dumps(value).encode()
        writer.write((f'HTTP/1.1 {status} Response\r\nContent-Type: application/json\r\n'
                      f'Content-Length: {len(body)}\r\nCache-Control: no-store\r\n'
                      'Connection: close\r\nX-Content-Type-Options: nosniff\r\n\r\n').encode() + body)
        await asyncio.wait_for(writer.drain(), 5)

    def require_same_origin(self, headers):
        host = headers.get('host', '')
        if self.public_origin:
            # The outer TLS proxy must preserve Host, including any custom port.
            expected = self.public_origin
            matches_host = expected == f'https://{host}'
        else:
            proto = headers.get('x-forwarded-proto', 'http').split(',')[0].strip()
            expected = f'{proto}://{host}'
            matches_host = proto in ('http', 'https') and bool(host)
        if not matches_host or headers.get('origin') != expected:
            raise RequestError(403, 'Same-origin request required')
        return expected

    async def configuration(self, reader, method, headers):
        if not self.editor.available():
            raise RequestError(403, 'Deployment editing unavailable')
        body = None
        origin = ''
        if method == 'POST':
            origin = self.require_same_origin(headers)
            if headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
                raise RequestError(415, 'JSON required')
            size = headers.get('content-length', '')
            if 'transfer-encoding' in headers or not re.fullmatch(r'[0-9]{1,6}', size) or not 0 < int(size) <= 65536:
                raise RequestError(413, 'Expected 1 to 65536 bytes')
            body = await asyncio.wait_for(reader.readexactly(int(size)), 5)
        elif method != 'GET':
            raise RequestError(405, 'GET or POST required')
        try:
            return await asyncio.to_thread(self.editor.request, body, origin=origin)
        except Conflict:
            raise RequestError(409, 'Deployment defaults changed. Reload before saving.') from None
        except PermissionError:
            raise RequestError(403, 'Deployment editing unavailable or field managed by deployment') from None
        except DurationRangeError as error:
            raise RequestError(400, str(error)) from None
        except (ValueError, TypeError, KeyError, RecursionError):
            raise RequestError(400, 'Check configuration values and manifest availability') from None
        except OSError:
            raise RequestError(500, 'Could not update configuration. Check appdata and reload.') from None

    async def hidden_files(self, reader, method, headers, *, public=False):
        body = None
        if method == 'POST' and not public:
            self.require_same_origin(headers)
            if headers.get('content-type', '').split(';')[0].strip().lower() != 'application/json':
                raise RequestError(415, 'JSON required')
            size = headers.get('content-length', '')
            if ('transfer-encoding' in headers or not re.fullmatch(r'[0-9]{1,8}', size)
                    or not 0 < int(size) <= MAX_HIDDEN_BYTES):
                raise RequestError(413, 'Hidden file request is too large')
            body = await asyncio.wait_for(reader.readexactly(int(size)), 10)
        elif method != 'GET':
            raise RequestError(405, 'Unsupported hidden file method')
        try:
            return await asyncio.to_thread(HiddenFiles(self.editor).request, body, public=public)
        except Conflict:
            raise RequestError(409, 'Hidden files changed elsewhere. Reload the list and review your edits.') from None
        except PermissionError as error:
            raise RequestError(403, str(error)) from None
        except InvalidHiddenFile as error:
            raise RequestError(422, str(error)) from None
        except (ValueError, TypeError, KeyError, RecursionError):
            raise RequestError(400, 'Invalid hidden file changes') from None
        except OSError:
            raise RequestError(500, 'Could not access the hidden file in appdata') from None

    async def handle(self, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        process = None
        disconnected = None
        fd = None
        admitted = started = False
        try:
            header = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
            if len(header) > 16384:
                raise RequestError(431, 'Request too large')
            lines = header.decode('iso-8859-1').split('\r\n')
            method, target, version = lines[0].split(' ')
            headers = {}
            for line in lines[1:]:
                if not line:
                    continue
                name, separator, value = line.partition(':')
                if not separator:
                    raise RequestError(400, 'Invalid request')
                headers[name.strip().lower()] = value.strip()
            if not target.startswith('/') or target.startswith('//'):
                raise RequestError(400, 'Invalid request')
            parsed = urlsplit(target)
            if parsed.path in ('/folderframe-api/hidden-files', '/folderframe-api/hidden-files/public'):
                result = await self.hidden_files(reader, method, headers, public=parsed.path.endswith('/public'))
                await self.reply(writer, 200, result)
                return
            if parsed.path == '/folderframe-api/config':
                result = await self.configuration(reader, method, headers)
                await self.reply(writer, 200, result)
                return
            if parsed.path == '/folderframe-api/refresh':
                if not self.refresh_enabled:
                    raise RequestError(404, 'Manual refresh is disabled')
                if method == 'GET':
                    query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True,
                        encoding='utf-8', errors='strict')
                    if set(query) != {'requestId'} or len(query['requestId']) != 1 or not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', query['requestId'][0]):
                        raise RequestError(400, 'One valid requestId is required')
                    result = refresh_status(self.refresh_path, query['requestId'][0])
                    if result is None:
                        raise RequestError(404, 'Refresh request not found')
                    await self.reply(writer, 200, result)
                    return
                if method != 'POST':
                    raise RequestError(405, 'POST required')
                self.require_same_origin(headers)
                request_id = headers.get('x-folderframe-request-id', '')
                if not re.fullmatch(r'[A-Za-z0-9_-]{8,128}', request_id):
                    request_id = uuid4().hex
                accepted_id, coalesced = request_refresh(self.refresh_path, request_id)
                await self.reply(writer, 202, {'accepted': True, 'requestId': accepted_id, 'coalesced': coalesced})
                return
            if method != 'GET':
                raise RequestError(405, 'GET required')
            if parsed.path == '/folderframe-api/capabilities':
                await self.reply(writer, 200, {'videoTranscode': self.enabled, 'mediaPath': '/photos/',
                                              'manualRefresh': self.refresh_enabled, 'configEditor': self.editor.available(),
                                              'hiddenFiles': HiddenFiles(self.editor).available()})
                return
            if parsed.path != '/folderframe-api/transcode' or not self.enabled:
                raise RequestError(404, 'Service unavailable')
            # We provide sequential streams, not byte-addressable proxy files.
            # Ignore Range and always return a full 200 stream, never fake 206.
            if re.search(r'%(?![0-9a-fA-F]{2})', parsed.query):
                raise RequestError(400, 'Invalid media path')
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, encoding='utf-8', errors='strict')
            if set(query) != {'path'} or len(query['path']) != 1:
                raise RequestError(400, 'One media path is required')
            if self.active >= self.limit:
                raise RequestError(503, 'Transcoder busy; try again later')
            fd = open_media(self.root, query['path'][0])
            container = input_format(fd)
            self.active += 1
            admitted = True
            disconnected = asyncio.create_task(reader.read(1))
            try:
                launch = asyncio.create_task(asyncio.create_subprocess_exec(
                    *ffmpeg_command(fd, container, self.threads, self.executable),
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, pass_fds=(fd,), limit=65536))
                try:
                    process = await asyncio.shield(launch)
                except asyncio.CancelledError:
                    # Shutdown can race process creation. Capture the child so
                    # the finally block still terminates and reaps it.
                    process = await launch
                    raise
            except OSError:
                raise RequestError(502, 'Video converter could not start') from None
            self.processes.add(process)
            os.close(fd)
            fd = None
            while True:
                read = asyncio.create_task(process.stdout.read(65536))
                try:
                    done, _ = await asyncio.wait((read, disconnected),
                        timeout=self.stall_timeout if started else self.startup_timeout,
                        return_when=asyncio.FIRST_COMPLETED)
                    if disconnected in done:
                        return
                    if read not in done:
                        raise RequestError(504, 'Video conversion stalled')
                    chunk = read.result()
                finally:
                    if not read.done():
                        read.cancel()
                        await asyncio.gather(read, return_exceptions=True)
                if not chunk:
                    code = await asyncio.wait_for(process.wait(), 2)
                    if not started or code:
                        raise RequestError(502, 'Video could not be converted')
                    writer.write(b'0\r\n\r\n')
                    await asyncio.wait_for(writer.drain(), self.stall_timeout)
                    return
                if not started:
                    writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: video/mp4\r\n'
                                 b'Transfer-Encoding: chunked\r\nCache-Control: no-store\r\n'
                                 b'Accept-Ranges: none\r\nConnection: close\r\n'
                                 b'X-Content-Type-Options: nosniff\r\n\r\n')
                    started = True
                writer.write(f'{len(chunk):x}\r\n'.encode() + chunk + b'\r\n')
                await asyncio.wait_for(writer.drain(), self.stall_timeout)
        except RequestError as error:
            if not started:
                await self.reply(writer, error.status, {'error': error.message})
            # After headers, close the incomplete chunked response. The browser
            # reports a media error and the viewer never attempts fallback twice.
        except (ValueError, UnicodeError, asyncio.LimitOverrunError):
            if not started:
                await self.reply(writer, 400, {'error': 'Invalid request'})
        except (ConnectionError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            pass
        finally:
            if disconnected:
                disconnected.cancel()
            try:
                if process:
                    cleanup = asyncio.create_task(terminate(process))
                    try:
                        await asyncio.shield(cleanup)
                    except asyncio.CancelledError:
                        # Shutdown may cancel a handler already cleaning up.
                        # Finish reaping before returning its capacity slot.
                        await cleanup
                        raise
            finally:
                self.processes.discard(process)
                if fd is not None:
                    os.close(fd)
                if admitted:
                    self.active -= 1
                writer.close()
                try:
                    if disconnected:
                        await asyncio.gather(disconnected, return_exceptions=True)
                    await asyncio.wait_for(writer.wait_closed(), 2)
                except (ConnectionError, asyncio.TimeoutError):
                    pass
                finally:
                    self.tasks.discard(task)

    async def close(self):
        tasks = list(self.tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def integer_setting(name, default, maximum):
    value = int(os.environ.get(name, default))
    if not 1 <= value <= maximum:
        raise ValueError(f'{name} is outside its allowed range')
    return value


async def main():
    enabled = os.environ.get('FOLDERFRAME_VIDEO_TRANSCODE', 'true')
    if enabled not in ('true', 'false'):
        raise ValueError('FOLDERFRAME_VIDEO_TRANSCODE must be true or false')
    refresh_enabled = os.environ.get('FOLDERFRAME_MANUAL_REFRESH', 'true')
    if refresh_enabled not in ('true', 'false'):
        raise ValueError('FOLDERFRAME_MANUAL_REFRESH must be true or false')
    service = TranscodeService(enabled=enabled == 'true',
        origin=os.environ.get('FOLDERFRAME_PUBLIC_ORIGIN', ''),
        limit=integer_setting('FOLDERFRAME_TRANSCODE_JOBS', 2, 8),
        threads=integer_setting('FOLDERFRAME_TRANSCODE_THREADS', 2, 16),
        refresh_enabled=refresh_enabled == 'true')
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopped.set)
    server = await asyncio.start_server(service.handle, '127.0.0.1', 8081, limit=16384)
    print('FolderFrame video fallback service ready', flush=True)
    async with server:
        await stopped.wait()
    await service.close()


if __name__ == '__main__':
    asyncio.run(main())
