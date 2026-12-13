#!/usr/bin/env python3
"""Upgrade and roll back the standard systemd deployment, preserving user state."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import time

APP = Path('/opt/ghost-tesla-ai')
CONFIG = Path('/etc/ghost-tesla-ai/ghost.env')
DATA = Path('/var/lib/ghost-tesla-ai')
SYSTEMD = Path('/etc/systemd/system')
BACKUPS = Path('/var/backups/tesla-intelligence-core')
WEB = 'ghost-tesla-ai-web.service'
COLLECTOR = 'ghost-tesla-ai-collector.service'
DEFAULT_UNITS = (WEB, COLLECTOR, 'ghost-tesla-ai-train.timer',
                 'ghost-tesla-ai-intelligence.timer', 'ghost-tesla-ai-neural.timer',
                 'ghost-forecast-quality-v2.timer', 'ghost-trip-quality-v32.timer',
                 'ghost-trip-shadow.timer', 'ghost-research-lab-sync.timer', 'ghost-research-lab-live.timer',
                 'ghost-research-lab-archive.timer', 'ghost-thermal-range-recorder.timer', 'ghost-thermal-shadow.timer',
                 'ghost-v5-research.timer', 'ghost-tessie-history.timer',
                 'ghost-preconditioning-shadow.timer', 'ghost-winter-score-sampler.timer',
                 'ghost-optional-intelligence.service',
                 'ghost-optional-memory.timer', 'ghost-optional-briefing.timer',
                 'ghost-optional-patterns.timer')
PARTS = ('genesis', 'ghost_tesla_ai', 'web', 'systemd', 'release-sidecars', 'optional-intelligence',
         'research-worker', 'scripts', 'VERSION', 'requirements.txt', 'requirements-starlink.txt',
         'install.sh', 'update.sh', 'uninstall.sh', 'LICENSE')
STANDARD_VERSION = re.compile(r'(?:1\.0\.0|2\.0\.0(?:-preview\.\d+)?)\Z')


def systemctl(*arguments, check=True):
    return subprocess.run(['systemctl', *arguments], check=check,
                          capture_output=True, text=True, timeout=120)


def status(command, unit):
    return systemctl(command, '--quiet', unit, check=False).returncode == 0


def write_json(path, value):
    pending = path.with_suffix('.tmp')
    pending.write_text(json.dumps(value, indent=2) + '\n')
    pending.replace(path)


def render_templates(source, user, group):
    files = {}
    for path in (source/'systemd/templates').glob('*.in'):
        name = path.name.removesuffix('.in')
        if not re.fullmatch(r'ghost-[a-z0-9-]+\.(service|timer)', name):
            raise ValueError(f'Unexpected unit name: {name}')
        files[name] = path.read_text().replace('__GHOST_USER__', user).replace('__GHOST_GROUP__', group)
    if not set(DEFAULT_UNITS) <= files.keys():
        raise ValueError('The package is missing expected core services')
    return files


def healthy(port):
    for _ in range(40):
        check = subprocess.run(['curl','-fsS','--max-time','3',f'http://127.0.0.1:{port}/api/health'],
                               capture_output=True, text=True)
        if check.returncode == 0:
            return
        time.sleep(2)
    raise RuntimeError('Dashboard startup check failed. See journalctl -u ' + WEB)


def database_backup(destination):
    source = DATA/'ghost_ai.sqlite3'
    if not source.is_file():
        return
    with sqlite3.connect(source.as_uri()+'?mode=ro', uri=True, timeout=5) as live, sqlite3.connect(destination) as backup:
        live.backup(backup, pages=512, sleep=.05)
        if backup.execute('PRAGMA quick_check').fetchone() != ('ok',):
            raise RuntimeError('The SQLite backup failed its integrity check')


def configured_port():
    for line in CONFIG.read_text().splitlines():
        if line.startswith('GHOST_AI_PORT='):
            value = int(line.split('=',1)[1].strip().strip("'\""))
            if 1 <= value <= 65535:
                return value
            raise ValueError('Configured dashboard port is invalid')
    return 8766


def restore(backup):
    meta = json.loads((backup/'manifest.json').read_text())
    prior = APP.with_name(meta['prior'])
    # Units are disabled before changing their executables, and restored verbatim.
    systemctl('stop',*meta['units'],check=False)
    systemctl('disable',*(unit for unit in meta['units'] if status('is-enabled',unit)),check=False)
    if prior.exists():
        if APP.exists():
            if (APP/'venv').exists():
                (APP/'venv').rename(prior/'venv')
            failed = APP.with_name(APP.name+'.replaced-'+backup.name)
            APP.rename(failed)
        prior.rename(APP)
    for unit, old in meta['units'].items():
        path = SYSTEMD/unit
        if old['present']:
            shutil.copy2(backup/'units'/unit, path)
        else:
            path.unlink(missing_ok=True)
    systemctl('daemon-reload')
    enabled = [u for u,v in meta['units'].items() if v['enabled']]
    active = [u for u,v in meta['units'].items() if v['active']]
    if enabled:
        systemctl('enable', *enabled)
    if active:
        systemctl('start', *active)
    if WEB in active:
        healthy(meta['port'])
    (BACKUPS/'pending').unlink(missing_ok=True)
    previous = meta.get('previous_backup')
    if previous:
        (BACKUPS/'latest').write_text(previous+'\n')
    else:
        (BACKUPS/'latest').unlink(missing_ok=True)
    print(f'Restored application and units. Configuration, credentials and history were preserved. Backup: {backup}')


def upgrade(source):
    if not CONFIG.is_file() or not (APP/'VERSION').is_file() or APP.is_symlink():
        raise ValueError('A standard installed configuration is required. Use install.sh for a fresh install.')
    if not STANDARD_VERSION.fullmatch((APP/'VERSION').read_text().strip()):
        raise ValueError('This installation has a custom version. Its code and services were left untouched.')
    if not STANDARD_VERSION.fullmatch((source/'VERSION').read_text().strip()):
        raise ValueError('The source package has no supported release version.')
    if source == APP or APP in source.parents:
        raise ValueError('Use a separately downloaded release checkout for updates.')
    for unit in (WEB, COLLECTOR):
        if not (SYSTEMD/unit).is_file() or (SYSTEMD/(unit+'.d')).exists():
            raise ValueError(f'{unit} is customized or missing. Its installation was left untouched.')
    if not (APP/'venv/bin/python').is_file():
        raise ValueError('The installed Python environment is missing.')
    user = systemctl('show',WEB,'-p','User','--value').stdout.strip()
    group = systemctl('show',WEB,'-p','Group','--value').stdout.strip() or user
    if not all(re.fullmatch(r'[a-z_][a-z0-9_-]*', value) for value in (user,group)) or user == 'root':
        raise ValueError('The installed service needs a non-root account.')
    rendered = render_templates(source,user,group)
    for path in (APP/'ghost_tesla_ai').glob('*.py'):
        if not (source/'ghost_tesla_ai'/path.name).exists():
            raise ValueError(f'An installed module is outside the package: {path.name}. No changes made.')
    for name in rendered:
        if (SYSTEMD/(name+'.d')).exists():
            raise ValueError(f'Custom systemd overrides exist for {name}. No changes made.')
    port = configured_port()
    backup = Path(tempfile.mkdtemp(prefix='upgrade-', dir=BACKUPS))
    (backup/'units').mkdir()
    config_backup = backup/'configuration'
    config_backup.mkdir(mode=0o700)
    for name in ('ghost.env', 'tessie.token', 'mqtt.password', 'intelligence.env', 'research.env'):
        path = CONFIG.parent/name
        if path.is_file():
            shutil.copy2(path, config_backup/name)
    prior = APP.with_name(APP.name+'.rollback-'+backup.name)
    pointer = BACKUPS/'latest'
    meta = {'prior':prior.name,'port':port,'units':{},
            'previous_backup':pointer.read_text().strip() if pointer.exists() else None}
    for unit in rendered:
        path = SYSTEMD/unit
        present = path.exists()
        meta['units'][unit] = {'present':present,'enabled':status('is-enabled',unit),'active':status('is-active',unit)}
        if present:
            shutil.copy2(path,backup/'units'/unit)
    write_json(backup/'manifest.json', meta)
    print(f'Local rollback backup: {backup}', flush=True)
    with tempfile.TemporaryDirectory(prefix='.tic-update-',dir=APP.parent) as scratch:
        staged = Path(scratch)/'application'
        staged.mkdir(mode=0o755)
        for name in PARTS:
            original = source/name
            if original.is_dir():
                shutil.copytree(original,staged/name,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
            elif original.is_file():
                shutil.copy2(original,staged/name)
        for path in (staged, *staged.rglob('*')):
            if path.is_file() and not path.is_symlink():
                path.chmod(0o755 if path.stat().st_mode & 0o111 else 0o644)
            elif path.is_dir() and not path.is_symlink():
                path.chmod(0o755)
        (BACKUPS/'pending').write_text(str(backup)+'\n')
        try:
            active = [u for u,v in meta['units'].items() if v['active']]
            if active:
                systemctl('stop', *active)
            database_backup(backup/'history.sqlite3')
            APP.rename(prior)
            staged.rename(APP)
            (prior/'venv').rename(APP/'venv')
            for unit,text in rendered.items():
                path = SYSTEMD/unit
                staged_unit = path.with_suffix('.tmp')
                staged_unit.write_text(text)
                staged_unit.chmod(0o644)
                staged_unit.replace(path)
            subprocess.run(['runuser', '-u', user, '--', str(APP/'venv/bin/python'),
                            '-B', '-m', 'ghost_tesla_ai.cli', 'init-db'],
                           cwd=APP, timeout=120, check=True)
            systemctl('daemon-reload')
            systemctl('enable','--now',*DEFAULT_UNITS)
            healthy(port)
            (BACKUPS/'latest').write_text(str(backup)+'\n')
            (BACKUPS/'pending').unlink(missing_ok=True)
        except BaseException:
            restore(backup)
            raise
    print('Upgrade passed dashboard health checks. Credentials, configuration and model data stayed in place.')


def interrupted(signum, frame):
    raise RuntimeError('Interrupted. Restoring the previous installation.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('upgrade','rollback'))
    parser.add_argument('--source',type=Path,default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error('Run the updater as an administrator')
    os.umask(0o077)
    signal.signal(signal.SIGTERM,interrupted)
    BACKUPS.mkdir(mode=0o700,exist_ok=True)
    with (BACKUPS/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        pending = BACKUPS/'pending'
        if args.action == 'upgrade':
            if pending.exists():
                raise RuntimeError('An interrupted update requires update.sh --rollback first.')
            upgrade(args.source.resolve())
        else:
            pointer = pending if pending.exists() else BACKUPS/'latest'
            backup = Path(pointer.read_text().strip()).resolve()
            if backup.parent != BACKUPS:
                raise ValueError('Invalid rollback backup path.')
            restore(backup)


if __name__=='__main__':
    try:
        main()
    except (OSError,ValueError,RuntimeError,subprocess.SubprocessError) as exc:
        raise SystemExit(f'Update stopped: {exc}') from None
