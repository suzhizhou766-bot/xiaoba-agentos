"""Portal for physically separate local tools. Core imports no tool packages.

Prototype only: no production listener, no provider access. A real 3D build
output is only ever *read*: `StagePortal` forwards static requests to the
isolated tool process after `_static_guard()` has rejected traversal, hidden
names, links and escapes from the registered read-only build root. The atlas is
a read-only mount (`catalog_mount`): nothing is copied and nothing is rewritten.
"""
import http.client
import json
import os
import socket
import stat
import urllib.parse
from pathlib import Path
from . import Module
from ..web import Route, Response, error

LIMIT = 96 * 1024 * 1024
STAGE_DIST = Path('小八3D导演台')/'dist'
THEME_REL = Path('workspace')/'ocean-material.js'
THEME_MODES = ('inject', 'dist', 'off')


def _real_dir(path, label):
    """Absolute, canonical, non-symlink directory or ValueError."""
    p = Path(str(path))
    if not p.is_absolute():
        raise ValueError(label + ' must be an absolute path')
    info = os.lstat(str(p))
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode) or p.resolve() != p:
        raise ValueError(label + ' must be a plain directory outside any link')
    return p


def _dist_root(ctx):
    """Registered read-only build-output root (`stage.dist_dir`), or None."""
    raw = (ctx.config.get('stage') or {}).get('dist_dir')
    if not raw:
        return None
    try:
        return _real_dir(raw, 'stage.dist_dir')
    except (OSError, ValueError):
        return None


def _theme_mode(ctx):
    mode = str((ctx.config.get('stage') or {}).get('theme_mode') or 'inject')
    return mode if mode in THEME_MODES else 'inject'


def _tree_rows(root):
    """Sorted (path, bytes) rows of a read-only tree; links are reported, never followed."""
    rows, links, stack = [], [], [()]
    while stack:
        parts = stack.pop()
        for entry in sorted(os.scandir(str(root.joinpath(*parts))), key=lambda e: e.name):
            rel = '/'.join(parts + (entry.name,))
            info = entry.stat(follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                links.append(rel)
            elif stat.S_ISDIR(info.st_mode):
                stack.append(parts + (entry.name,))
            elif stat.S_ISREG(info.st_mode):
                rows.append((rel, info.st_size))
            else:
                links.append(rel)
    rows.sort()
    return rows, sorted(links)


def catalog_mount(ctx):
    """Read-only catalog mount: validate `atlas.dir`, copy nothing, write nothing.

    The directory must be absolute, canonical, free of links in its chain and
    not writable by group or other, so no other permission holder can mutate
    what the portal serves.
    """
    raw = (ctx.config.get('atlas') or {}).get('dir')
    if not raw:
        return {'present': False, 'mode': 'absent', 'copied': 0}
    root = _real_dir(raw, 'atlas.dir')
    node = Path(root.anchor)
    for part in root.parts[1:]:
        node = node/part
        info = os.lstat(str(node))
        if stat.S_ISLNK(info.st_mode):
            raise ValueError('atlas.dir must not contain a symbolic link: ' + node.as_posix())
    info = os.lstat(str(root))
    if info.st_mode & 0o022:
        raise ValueError('atlas.dir must not be group/other writable')
    if info.st_uid != os.getuid() and not (info.st_mode & 0o005):
        raise ValueError('atlas.dir is not readable by this user')
    rows, links = _tree_rows(root)
    return {'present': True, 'mode': 'read-only-mount', 'root': str(root), 'entries': len(rows),
            'bytes': sum(size for _, size in rows), 'links': links, 'copied': 0, 'writable': False,
            'index_present': (root/'index.html').is_file(), 'note': '只读挂载，不复制、不改写'}


class Local(http.client.HTTPConnection):
    def __init__(self, path, timeout, port):
        super().__init__('127.0.0.1', port, timeout=timeout)
        self.path = Path(path)

    def connect(self):
        parent = self.path.parent
        if parent.resolve() != parent or (parent.stat().st_mode & 0o077):
            raise OSError('private runtime directory required')
        info = self.path.lstat()
        if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid()
                or parent.stat().st_uid != os.getuid()):
            raise OSError('tool not running')
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def read_reply(conn, target, method='GET', data=None, limit=2048):
    # Fixed relative path, no proxy resolution, no redirects and no retries.
    try:
        conn.request(method, target, body=data, headers={'Content-Type':'application/json','Origin':'http://127.0.0.1:%d'%conn.port})
        reply = conn.getresponse()
        if reply.status not in (200,400,403,404,409,413,503):
            raise OSError('unrecognized tool reply')
        body = reply.read(limit + 1)
        if len(body) > limit:
            raise OSError('tool response too large')
        return reply.status, body, reply.getheader('Content-Type', '').split(';')[0]
    finally:
        conn.close()


def key_health(ctx):
    port = int(ctx.config['keypool']['port'])
    try:
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=.45)
        code, body, kind = read_reply(c, '/healthz')
        ok=json.loads(body)
        return code==200 and kind=='application/json' and type(ok) is dict and list(ok)==['ok'] and ok['ok'] is True
    except (OSError, ValueError, http.client.HTTPException):
        return False


class KeyPoolPortal(Module):
    id, title = 'keypool', 'Key 池'
    def health(self):
        return ({'status':'ok','detail':'本机代理健康端点响应，未检测上游'}
                if key_health(self.ctx) else {'status':'warn','detail':'独立代理未就绪'})
    def routes(self):
        return [Route('GET','/api/peripherals/keypool',lambda req:(200,self.health()),'read')]


class Detached(Module):
    def call(self, target, method='GET', data=None, health=False):
        run = Path(self.ctx.config.get('peripheral_runtime', Path(self.ctx.config['root'])/'run'/'tools'))
        run = Path(self.ctx.config.get('peripheral_instances',{}).get(self.id,run))
        c = Local(run/(self.id+'.sock'), .4 if health else 8, self.ctx.port)
        return read_reply(c, target, method, data, 1024 if health else LIMIT)

    def health(self):
        try:
            status, body, _ = self.call('/healthz', health=True)
            if status == 200 and json.loads(body) == {'service': self.id, 'version': 1, 'ready': True}:
                return {'status':'ok', 'detail':'独立工具可用'}
        except (OSError, ValueError, http.client.HTTPException):
            pass
        return {'status':'warn','detail':'独立工具未就绪，其他页面仍可用'}

    def serve(self, req):
        path = req.path
        if not path.startswith('/'+self.id+'/') and path != '/'+self.id:
            return error(404,'未登记地址')
        try:
            # Pass only known parameters. Never pass request headers or browser identity.
            params = {k:req.param(k) for k in ('id','h','type') if k in req.query}
            url = path + (('?' + urllib.parse.urlencode(params)) if params else '')
            code, body, kind = self.call(url, req.method, req.body() if req.method=='POST' else None)
            allowed = {'text/html','text/javascript','text/css','image/png','image/jpeg','image/svg+xml','image/webp',
                       'application/json','model/gltf-binary','model/gltf+json','application/octet-stream',
                       'image/x-icon','font/woff2','application/wasm','text/plain'}
            if kind not in allowed:
                return error(502,'工具响应格式不符')
            if '/api/' in path and kind not in {'application/json','application/octet-stream',
                    'image/png','image/jpeg','image/webp','model/gltf-binary'}:
                return error(502,'非预期接口响应')
            return Response(code, body, kind + ('; charset=utf-8' if kind.startswith('text/') else ''), csp=self.policy())
        except (OSError, http.client.HTTPException):
            if path in ('/'+self.id,'/'+self.id+'/'):
                page = '<!doctype html><meta charset="utf-8"><p>'+self.title+'暂不可用。独立工具启动后，请点重新载入。</p>'
                return Response(503,page.encode(),'text/html; charset=utf-8',csp="default-src 'none';frame-ancestors 'self'")
            return error(503,'独立工具未就绪')


class DirectorPortal(Detached):
    id, title = 'director','导演台'
    def routes(self):
        return [Route('GET','/director',self.serve,'page'),Route('GET','/director/',self.serve,'page'),
                Route('GET','/director/migration',self.serve,'read')]
    def policy(self):
        services = ' '.join('http://127.0.0.1:%d'%p for p in self.ctx.config['director']['service_ports'])
        return ("frame-ancestors 'self'; frame-src 'none'; base-uri 'none'; form-action 'none'; "
                "connect-src http://127.0.0.1:%d/director/ %s data: blob:"%(self.ctx.port,services))


class StagePortal(Detached):
    id, title = 'stage','3D 导演台'
    def policy(self):
        root = 'http://127.0.0.1:%d/stage/' % self.ctx.port
        return ("default-src 'none'; script-src %s 'wasm-unsafe-eval' blob:; style-src %s 'unsafe-inline'; "
                "img-src %s data: blob:; media-src %s data: blob:; font-src %s data:; worker-src %s blob:; "
                "connect-src %s data: blob:; frame-ancestors 'self'; frame-src 'none'; base-uri 'none'; form-action 'none'"
                % ((root,) * 7))

    def _static_guard(self, path):
        """Reject `..`, hidden names, links and escapes from the registered dist root.

        Returns None when the path may be forwarded to the isolated tool process,
        otherwise a 404 (unregistered) or 503 (dist root unusable) response.
        """
        rel = path[len('/' + self.id):].strip('/')
        if not rel:
            return None
        raw = urllib.parse.unquote(rel)
        parts = [p for p in raw.split('/') if p]
        if ('\\' in raw or '\x00' in raw or not parts or any(p in ('.', '..') or p.startswith('.')
                                                           for p in parts)):
            return error(404, '未登记地址')
        root = _dist_root(self.ctx)
        if root is None:
            return None
        candidate = root.joinpath(*parts)
        if not candidate.is_relative_to(root):
            return error(404, '未登记地址')
        node = root
        for part in parts:
            node = node/part
            try:
                info = node.lstat()
            except OSError:
                return None
            if stat.S_ISLNK(info.st_mode):
                return error(404, '未登记地址')
        return None

    def theme_state(self):
        """Cross-module dependency state: /stage/workspace/ocean-material.js."""
        root = _dist_root(self.ctx)
        present = bool(root is not None and (root/THEME_REL).is_file())
        mode = _theme_mode(self.ctx)
        return {'mode': mode, 'route': '/stage/' + THEME_REL.as_posix(), 'injected': mode == 'inject',
                'dist_present': present, 'collision': present,
                'provider': {'inject': 'core', 'dist': 'stage dist', 'off': 'none'}[mode],
                'note': '主题脚本是核心→3D 的跨模块依赖，真实 3D 进程不贡献该文件'}

    def static(self, req):
        if req.path.startswith('/stage/api/'):
            return error(404, '未登记接口')
        blocked = self._static_guard(req.path)
        if blocked is not None:
            return blocked
        return self.serve(req)

    def routes(self):
        return [
            Route('GET','/stage',self.serve,'page'),
            Route('GET','/stage/',self.static,'page',prefix=True),
            *(Route('GET','/stage/api/'+name,self.serve,'read') for name in ('draft','library','asset')),
            Route('GET','/stage/api/compose',lambda req:(200,{'available':False,'models':[],'followsClient':False,
                'reason':'隔离环境不接入模型与认证'}),'read'),
            Route('POST','/stage/api/draft',self.serve,'post',max_body=32*1024*1024),
            Route('POST','/stage/api/assets/missing',self.serve,'post'),
            Route('POST','/stage/api/asset',self.serve,'post',max_body=LIMIT),
        ]
