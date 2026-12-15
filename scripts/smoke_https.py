"""Run inside a disposable deployment image with no published ports or mounts."""
import http.client
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import time

APP = Path('/usr/share/folderframe')
PUBLIC = 'https://localhost:8443'
CONFIG = Path('/config/folderframe.config.json')
RUNTIME = Path('/run/folderframe/folderframe.config.json')


def run(tmp):
    if CONFIG.exists() or RUNTIME.exists():
        raise RuntimeError('Run only in a disposable image with no existing configuration')

    def request(path, data=None, origin=PUBLIC, host='localhost:8443'):
        conn = http.client.HTTPSConnection('localhost', 8443, context=tls, timeout=5)
        try:
            headers = {'Host': host, 'Origin': origin, 'Content-Type': 'application/json'}
            body = json.dumps(data) if data is not None else None
            conn.request('POST' if body else 'GET', '/folderframe-api/' + path, body, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    env = dict(os.environ, XDG_DATA_HOME=tmp, XDG_CONFIG_HOME=tmp,
               FOLDERFRAME_CONFIG_EDITOR='true', FOLDERFRAME_PUBLIC_ORIGIN=PUBLIC)
    original = {'sources': [{'id': 'photos', 'label': 'Photos', 'path': 'photos/'}],
                'defaults': {'interval': 5}}
    CONFIG.write_text(json.dumps(original))
    RUNTIME.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, APP / 'config_editor.py', CONFIG, RUNTIME], check=True, env=env)
    # Keep the bundled HTTP proxy intact. Add a TLS listener forwarding to it.
    bundled = Path('/etc/caddy/Caddyfile').read_text().replace('auto_https off', 'auto_https disable_redirects')
    caddyfile = Path(tmp) / 'Caddyfile'
    caddyfile.write_text(bundled.replace('admin off', 'admin off\n\tskip_install_trust') + """
https://localhost:8443 {
    tls internal
    reverse_proxy 127.0.0.1:8080
}
""")
    api = subprocess.Popen([sys.executable, APP / 'transcode_service.py'], env=env)
    try:
        caddy = subprocess.Popen(['caddy', 'run', '--config', caddyfile, '--adapter', 'caddyfile'], env=env)
        try:
            ca = Path(tmp) / 'caddy/pki/authorities/local/root.crt'
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline and api.poll() is None and caddy.poll() is None:
                try:
                    tls = ssl.create_default_context(cafile=str(ca))
                    if request('capabilities')[1]['configEditor']:
                        break
                except (OSError, ValueError, KeyError):
                    pass
                time.sleep(0.2)
            else:
                raise RuntimeError('TLS proxy did not become ready')

            status, state = request('config')
            assert status == 200
            change = {'revision': state['revision'], 'changes': {'defaults': {'interval': 10}}}
            status, reply = request('config', change)
            assert status == 200, (status, reply)
            change = {'revision': reply['revision'], 'changes': {'defaults': {'interval': 30}}}
            for origin in ('https://other.example', 'http://localhost:8443', 'https://localhost'):
                assert request('config', change, origin)[0] == 403
            assert json.loads(CONFIG.read_text())['defaults']['interval'] == 10
            assert json.loads(RUNTIME.read_text())['defaults']['interval'] == 10
            assert request('refresh', {}, 'https://other.example')[0] == 403
            assert request('refresh', {})[0] == 202
            print('HTTPS editor, runtime, cross-origin rejection and manual refresh passed')
        finally:
            caddy.terminate()
            caddy.wait(timeout=15)
    finally:
        api.terminate()
        api.wait(timeout=10)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        run(directory)
