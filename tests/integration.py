"""Smoke-test the production exporter with a fake API and a host bind mount."""
import os
import json
from pathlib import Path
import subprocess
import tempfile
import time
import uuid

root = Path(__file__).resolve().parent.parent


def main():
    with tempfile.TemporaryDirectory(prefix='adif-test-') as directory:
        # Only this disposable test directory is shared across arbitrary host/container UIDs.
        os.chmod(directory, 0o777)
        env = dict(os.environ, WAVELOG_URL='http://api:8000',
                   EXPORT_UID='10001', EXPORT_GID='10001',
                   EXPORT_IMAGE='wavelog-adif-exporter:integration-test')
        mount_override = Path(directory) / 'bind-mount.json'
        mount_override.write_text(json.dumps({'services': {'exporter': {
            'volumes': [directory + ':/exports']}}}))
        base = ['docker', 'compose', '--project-directory', str(root),
                '-f', str(root / 'compose.yaml'), '-f', str(root / 'tests/compose.yaml'),
                '-f', str(mount_override),
                '-p', 'adif-test-' + uuid.uuid4().hex[:10]]

        def run(*args, ok=True, oneshot=False):
            command = base + (['-f', str(root / 'compose.once.yaml')] if oneshot else [])
            result = subprocess.run(command + list(args), env=env, text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            if ok and result.returncode:
                raise RuntimeError(result.stdout)
            return result

        def execute(*args, ok=True):
            return run('exec', '-T', 'exporter', *args, ok=ok)

        try:
            production = subprocess.run(
                ['docker', 'compose', '--project-directory', str(root), '-f', str(root / 'compose.yaml'),
                 'config', '--format', 'json'], env=env, text=True, capture_output=True, check=True)
            service = json.loads(production.stdout)['services']['exporter']
            assert 'build' not in service and 'tmpfs' not in service
            print('Building and starting isolated bind-mount test stack', flush=True)
            run('up', '-d', '--build')
            for _ in range(90):
                if execute('python', '/app/exporter.py', 'health', ok=False).returncode == 0:
                    break
                time.sleep(1)
            else:
                raise RuntimeError('No fresh export: ' + run('logs').stdout)
            path = Path(directory) / 'wavelog.adi'
            before = path.stat().st_mtime_ns
            content = path.read_text()
            assert content.count('<EOH>') == 1 and content.count('<EOR>') == 2, content
            time.sleep(0.1)
            execute('python', '/app/exporter.py', 'once')
            assert path.stat().st_mtime_ns > before
            assert path.read_text() == content
            assert execute('id', '-u').stdout.strip() == '10001'
            # Read the same published file from a separate process, as a local consumer does.
            assert subprocess.check_output(['cat', str(path)], text=True) == content
            before_restart = path.stat().st_mtime_ns
            run('restart', 'exporter')
            for _ in range(30):
                if path.stat().st_mtime_ns > before_restart:
                    break
                time.sleep(1)
            else:
                raise RuntimeError('Restart did not generate a fresh export')
            execute('python', '/app/exporter.py', 'health')
            # Exercise the public one-shot deployment, not exec into the daemon.
            run('stop', 'exporter')
            service = json.loads(run('config', '--format', 'json', oneshot=True).stdout)['services']['exporter']
            assert service['command'] == ['once']
            assert service['restart'] == 'no'
            assert service['healthcheck']['disable'] is True
            before_once = path.stat().st_mtime_ns
            run('run', '--rm', '--no-deps', '-T', 'exporter', oneshot=True)
            assert path.stat().st_mtime_ns > before_once
            assert path.read_text() == content
            run('run', '--rm', '--no-deps', '-T', 'exporter', 'health', oneshot=True)
            assert not run('ps', '--status', 'running', '-q', 'exporter').stdout.strip()
            assert len(run('ps', '-a', '-q', 'exporter').stdout.split()) == 1  # stopped daemon only
            # An unreachable API must produce a failure exit without replacing the export.
            run('stop', 'api')
            last_success = path.stat().st_mtime_ns
            result = run('run', '--rm', '--no-deps', '-T', 'exporter', oneshot=True, ok=False)
            assert result.returncode == 1, result.stdout
            assert path.stat().st_mtime_ns == last_success and path.read_text() == content
            # Native Linux preserves container ownership; set mtime as that same UID.
            run('run', '--rm', '--no-deps', '-T', '--entrypoint', 'python', 'exporter',
                '-c', "import os,time; os.utime('/exports/wavelog.adi', (time.time()-7200,)*2)",
                oneshot=True)
            result = run('run', '--rm', '--no-deps', '-T', 'exporter', 'health', oneshot=True, ok=False)
            assert result.returncode == 1, result.stdout
            print('PASS: persistent startup/restart, host bind mount, one-shot success/failure/cleanup and freshness checks', flush=True)
        finally:
            run('down', '--remove-orphans', ok=False)
            # The container-owned lock and export must remain deletable by the host test user.
            for path in Path(directory).iterdir():
                path.unlink()


if __name__ == '__main__':
    main()
