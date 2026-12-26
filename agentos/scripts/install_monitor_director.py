"""Paired local presentation asset. Only the user's terminal switch uses --apply."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import re
import tempfile

ASSET = "src/xiaoba_monitor_shared/director.html"


def checked(path):
    if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("director requires an independent regular file without symbolic links")
    return path.read_bytes()


def digest(content):
    return hashlib.sha256(content).hexdigest()


def install(project, monitor, source, previous, current, apply=False):
    """Pin both manifests and content. No arbitrary destination or installation mapping."""
    if previous == current:
        raise ValueError("distinct releases required")
    active = digest(checked(project / 'SOURCE_MANIFEST.json'))
    if active not in (previous, current) or (apply and active != current):
        raise ValueError("unexpected active release")
    raw = checked(source / 'SOURCE_MANIFEST.json')
    payload = checked(source / ASSET)
    if digest(raw) != current or json.loads(raw)['files'][ASSET] != digest(payload):
        raise ValueError("unverified director source")
    declaration = checked(source / 'docs/DEPLOYMENT.json')
    if (digest(declaration) != json.loads(raw)['files']['docs/DEPLOYMENT.json']
            or json.loads(declaration)['from_source_manifest_sha256'] != previous):
        raise ValueError("wrong predecessor")
    releases = project / '.runtime/releases'
    history = checked(source / 'docs/HISTORY_VERSIONS.json')
    if digest(history) != json.loads(raw)['files']['docs/HISTORY_VERSIONS.json']:
        raise ValueError("unverified predecessor version")
    version = json.loads(history)['records'][-2]['version']
    if not re.fullmatch(r'v[0-9]+[.][0-9]+[.][0-9]+', version):
        raise ValueError("invalid predecessor version")
    predecessor = releases / version / 'agentos/SOURCE_MANIFEST.json' 
    old = checked(predecessor)
    if digest(old) != previous:
        raise ValueError("wrong predecessor manifest")
    expected = json.loads(old)['files'][ASSET]
    target = monitor / 'director.html'
    actual = digest(checked(target))
    if actual not in {expected, digest(payload)}:
        raise ValueError("local director drift")
    if apply and actual != digest(payload):
        fd, temp = tempfile.mkstemp(prefix='.director-stage-', dir=monitor)
        with os.fdopen(fd, 'wb') as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        if (digest(checked(target)) != expected or digest(checked(Path(temp))) != digest(payload)
                or digest(checked(project / 'SOURCE_MANIFEST.json')) != current):
            raise ValueError("director staging conflict")
        os.replace(temp, target)
        if digest(checked(target)) != digest(payload):
            raise ValueError("director readback failed")
    return {'changed': actual != digest(payload), 'after': digest(payload), 'apply': apply}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--previous', required=True)
    parser.add_argument('--current', required=True)
    parser.add_argument('--project', type=Path, default=None)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    home = Path.home() / 'Documents'
    project = args.project
    if project is None:
        preferred = home / '小八AgentOS 2.0'
        legacy = home / '小八AgentOS'
        project = preferred if (preferred.exists() or not legacy.exists()) else legacy
    result = install(project, home / '私人助理/工具/小八监看',
                     Path(__file__).resolve().parents[1], args.previous, args.current, args.apply)
    print("导演台页面已核验" if args.apply else "导演台安装范围已核验", result['after'][:12])
