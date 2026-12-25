#!/usr/bin/env python3
"""Local review center. Verified AgentOS CLI owns review and publication.
Operational mirrors never contain unreviewed model output or user notes.
"""
from __future__ import annotations
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import re
from pathlib import Path
import secrets
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote

ROOT = Path('/Users/suzhizhou/Documents/小八AgentOS 2.0')
_LEGACY_ROOT = Path('/Users/suzhizhou/Documents/小八AgentOS')
HERE = Path(__file__).resolve().parent
PENDING = {'pending_delivery_review','revision_requested','delivery_approved','pending_final_review','publication_failed','revalidation_required'}
LABELS = {'pending_delivery_review':'待初审','revision_requested':'待修改','delivery_approved':'待终审','pending_final_review':'终审发布待完成','publication_failed':'发布失败待处理','revalidation_required':'待重新验证','delivery_rejected':'初审不采用','final_rejected':'终审不采用','published':'已发布','retired':'已退役'}

def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

def file_identity(path):
    target=Path(path).expanduser()
    try: resolved=target.resolve()
    except OSError: resolved=target
    try: st=resolved.stat()
    except OSError: return {'path':str(resolved),'exists':False,'dev':None,'ino':None}
    return {'path':str(resolved),'exists':True,'dev':int(st.st_dev),'ino':int(st.st_ino)}

def _fast_navigation():
    """The review note mirrors the queue unless the creative fast track is released.

    Imported lazily on purpose: this asset module must stay importable on its own,
    and a build without the creative track must behave exactly like the shipped
    default, i.e. keep writing the dynamic mirror.
    """
    try:
        from ..creative_track import FAST_POLICY_RELEASED
    except ImportError:
        return False
    return FAST_POLICY_RELEASED is True


@contextlib.contextmanager
def publication_lock(runtime):
    # Same order as MemoryBridge: runtime directory then existing publication lock.
    deadline = time.monotonic() + 8
    def take(fd):
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError('另一个内容发布或版本切换仍在执行，请稍后重试') from None
                time.sleep(min(0.05, remaining))
    fd = os.open(runtime, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        take(fd)
        fd_lock = os.open(runtime / 'memory-publication.lock',
                          os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            take(fd_lock)
            yield
        finally:
            os.close(fd_lock)
    finally:
        os.close(fd)


def atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.'+path.name+'.'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(text, encoding='utf-8'); os.chmod(temporary, 0o600)
    os.replace(temporary, path)

def regular_digest(folder, name):
    """Refuse redirects, special files, races and unbounded reads. Never return body text."""
    if folder.is_symlink() or folder.parent.is_symlink() or Path(name).name != name:
        return None
    try:
        path = folder/name
        prior = path.lstat()
        if not stat.S_ISREG(prior.st_mode) or prior.st_nlink != 1 or prior.st_size > 4*1024*1024:
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or not os.path.samestat(prior, opened):
                return None
            data = stream.read(4*1024*1024 + 1)
            after = path.lstat()
            if (not os.path.samestat(prior, after) or len(data) != prior.st_size
                    or prior.st_ctime_ns != after.st_ctime_ns or prior.st_mtime_ns != after.st_mtime_ns):
                return None
            return hashlib.sha256(data).hexdigest()
    except (OSError, ValueError):
        return None


def unresolved_files(folder, names, pending):
    """Only a unique, verified triple explains a file outside memory_candidates."""
    if not isinstance(pending, list) or any(not isinstance(r, dict) for r in pending):
        return names
    remaining = []
    for name in names:
        path = folder/name
        rows = [r for r in pending if r.get('task_id') == path.stem or r.get('staged_path') == str(path)]
        if len(rows) == 1:
            row = rows[0]
            expected = row.get('candidate_sha256')
            if (row.get('queue_status') == 'awaiting_value_review'
                    and row.get('task_id') == path.stem and row.get('staged_path') == str(path)
                    and expected and regular_digest(folder, name) == expected):
                continue
        remaining.append(name)
    return remaining


class Center:
    def __init__(self, root=None, port=8797, config_path=None):
        default_root = ROOT if (ROOT.exists() or not _LEGACY_ROOT.exists()) else _LEGACY_ROOT
        base_root = Path(root) if root is not None else default_root
        self.config_path=Path(config_path) if config_path else base_root/'config/agentos.json'
        raw_bytes=self.config_path.read_bytes()
        self.config_sha256=hashlib.sha256(raw_bytes).hexdigest()
        self.config=json.loads(raw_bytes.decode('utf-8'))
        self.root=Path(root) if root is not None else Path(self.config.get('project_dir') or base_root)
        # Database and working directory follow the configuration, not the code location.
        runtime_dir=Path(self.config['runtime_dir'])
        self.db=runtime_dir/'agentos.sqlite3'
        self.db_identity=file_identity(self.db)
        self.generation=f'{os.getpid()}:{uuid.uuid4().hex[:12]}'
        self.runtime=runtime_dir/'review-center'; self.runtime.mkdir(parents=True,exist_ok=True)
        self.vault=Path(self.config['memory']['obsidian_vault'])
        self.graph=Path(self.config['memory']['knowlp_graph_dir'])
        self.url=f'http://127.0.0.1:{port}'
        self.verifier=Path.home()/'.agents/skills/xiaoba-agentos/scripts/verify-release'
        self.lock=threading.RLock(); self.csrf=secrets.token_urlsafe(32)
        self._inflight_lock=threading.Lock(); self._inflight={}
        self._probe_lock=threading.Lock(); self._probe_conn=None; self._probe_ident=None
        self._cached_formal_paths=(); self._views_cache=None
        self.sync_status={'ok':False,'state':'starting'}; self.last_fingerprint=None; self.binding={}
        self.journal_path=self.runtime/'submissions.sqlite3'
        with contextlib.closing(sqlite3.connect(self.journal_path)) as conn, conn:
            conn.execute('CREATE TABLE IF NOT EXISTS submissions (id TEXT PRIMARY KEY, digest TEXT NOT NULL, request TEXT NOT NULL, result TEXT, created REAL NOT NULL)')
        os.chmod(self.journal_path,0o600)

    def identity_state(self, port=None, managed_by=None):
        record={
            'pid': os.getpid(),
            'config_path': str(self.config_path.resolve()),
            'config_sha256': self.config_sha256,
            'database_path': str(self.db.expanduser().resolve()),
            'database_identity': dict(self.db_identity),
            'process_generation': self.generation,
            'public_url': self.url,
            'started_at': time.time(),
        }
        if port is not None: record['port']=int(port)
        if managed_by is not None: record['managed_by']=managed_by
        return record

    def _coalesce_read(self, key, fn):
        lock = getattr(self, '_inflight_lock', None)
        if lock is None:
            lock = threading.Lock()
            self._inflight_lock = lock
            self._inflight = {}
        with lock:
            flight = self._inflight.get(key)
            owner = flight is None
            if owner:
                flight = [threading.Event(), None, None]
                self._inflight[key] = flight
        if owner:
            try:
                flight[1] = fn()
            except BaseException as exc:
                flight[2] = exc
                raise
            finally:
                with lock:
                    if self._inflight.get(key) is flight:
                        self._inflight.pop(key, None)
                flight[0].set()
        else:
            flight[0].wait()
            if flight[2] is not None:
                raise flight[2]
        return json.loads(json.dumps(flight[1], ensure_ascii=False))

    def _check_local_identity(self):
        if hasattr(self, 'config_path') and hasattr(self, 'config_sha256'):
            try:
                current_sha=hashlib.sha256(self.config_path.read_bytes()).hexdigest()
            except OSError as exc:
                raise RuntimeError('裁决中心配置文件不可读，请检查后重启') from exc
            if current_sha!=self.config_sha256:
                raise RuntimeError('裁决中心配置内容在启动后已变化，请重启裁决中心以保持 B09 一致')
        db_id = getattr(self, 'db_identity', None)
        if isinstance(db_id, dict) and db_id.get('exists'):
            live_db=file_identity(self.db)
            if not live_db.get('exists') or (live_db['dev'],live_db['ino'])!=(db_id['dev'],db_id['ino']):
                raise RuntimeError('裁决中心绑定的运行数据库已被替换，请重启裁决中心')

    def health_status(self):
        """Lightweight liveness check; never exposes CSRF or write credentials."""
        self._check_local_identity()
        binding = getattr(self, 'binding', None) or {}
        return {
            'ok': True,
            'release': binding.get('current_release'),
            'config_sha256': getattr(self, 'config_sha256', None),
            'process_generation': getattr(self, 'generation', None),
        }

    def _db_data_version(self):
        lock = getattr(self, '_probe_lock', None)
        if lock is None:
            lock = threading.Lock()
            self._probe_lock = lock
        with lock:
            live = file_identity(self.db)
            if not live.get('exists'):
                return None
            ident = (live['dev'], live['ino'])
            conn = getattr(self, '_probe_conn', None)
            if conn is None or getattr(self, '_probe_ident', None) != ident:
                if conn is not None:
                    with contextlib.suppress(sqlite3.Error):
                        conn.close()
                conn = sqlite3.connect('file:'+str(self.db)+'?mode=ro', uri=True, timeout=5, check_same_thread=False)
                self._probe_conn = conn
                self._probe_ident = ident
            dv = int(conn.execute('PRAGMA data_version').fetchone()[0])
            head = conn.execute('SELECT count(*), max(sequence) FROM events').fetchone()
            holds = conn.execute("SELECT count(*), sum(CASE WHEN status='pending' THEN 1 ELSE 0 END) FROM constraint_holds").fetchone()
            revs = conn.execute('SELECT count(*), coalesce(max(rowid), 0) FROM memory_reviews').fetchone()
            return (
                ident,
                self._stat_sig(self.db),
                self._stat_sig(str(self.db) + '-wal'),
                dv,
                int(head[0] or 0),
                int(head[1] or 0),
                int(holds[0] or 0),
                int(holds[1] or 0),
                int(revs[0] or 0),
                int(revs[1] or 0),
            )

    @staticmethod
    def _stat_sig(path):
        try:
            st = Path(path).lstat()
            return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, stat.S_ISLNK(st.st_mode))
        except OSError:
            return None

    def _views_signature(self):
        self._check_local_identity()
        db_ver = self._db_data_version()
        if db_ver is None:
            return None
        cfg = getattr(self, 'config', None) or {}
        rel_cfg = cfg.get('release') if isinstance(cfg.get('release'), dict) else {}
        idx_path = Path(str(rel_cfg.get('index_path', ''))).expanduser() if rel_cfg.get('index_path') else None
        idx_sha = None
        if idx_path and idx_path.is_file() and not idx_path.is_symlink():
            idx_sha = hashlib.sha256(idx_path.read_bytes()).hexdigest()
        binding = getattr(self, 'binding', None) or {}
        rel_dir = Path(binding['release_dir']) if binding.get('release_dir') else None
        files_sig = self._stat_sig(rel_dir / 'FILES.sha256') if rel_dir else None
        runtime_manifest_sig = self._stat_sig(getattr(self, 'root', ROOT) / 'SOURCE_MANIFEST.json')
        folder = self.db.parent / 'memory-outbox'
        outbox_dir_sig = self._stat_sig(folder)
        outbox_sigs = []
        if folder.is_dir() and not folder.is_symlink():
            for entry in sorted(folder.iterdir()):
                if entry.suffix in {'.md', '.published'}:
                    outbox_sigs.append((entry.name, self._stat_sig(entry)))
        candidate_sigs = []
        with self.read() as conn:
            for row in conn.execute('SELECT task_id,status,evidence_sha256,updated_at,staged_path,published_path FROM memory_candidates ORDER BY task_id'):
                sp = row['staged_path']
                pp = row['published_path']
                candidate_sigs.append((
                    row['task_id'], row['status'], row['evidence_sha256'], row['updated_at'],
                    self._stat_sig(sp) if sp else None,
                    self._stat_sig(Path(sp).with_suffix('.published')) if sp else None,
                    self._stat_sig(pp) if pp else None,
                ))
        formal_draft_sigs = [
            (p, self._stat_sig(p)) for p in getattr(self, '_cached_formal_paths', ())
        ]
        return (
            getattr(self, 'config_sha256', None),
            idx_sha,
            files_sig,
            runtime_manifest_sig,
            db_ver,
            outbox_dir_sig,
            tuple(outbox_sigs),
            tuple(candidate_sigs),
            tuple(formal_draft_sigs),
        )

    def verify(self):
        self._check_local_identity()
        r=subprocess.run([str(self.verifier),'--config',str(self.config_path)],capture_output=True,text=True,timeout=45)
        value=json.loads(r.stdout)
        if r.returncode or not value.get('ok'): raise RuntimeError('AgentOS 发布完整性检查未通过')
        # The page, the verification and the review action must all use this one configuration.
        if not value.get('config_path') or Path(value['config_path']).resolve()!=self.config_path.resolve():
            raise RuntimeError('发布校验使用的配置与裁决中心配置不一致')
        self.binding=value
        return value

    @contextlib.contextmanager
    def read(self):
        conn=sqlite3.connect('file:'+str(self.db)+'?mode=ro',uri=True,timeout=5); conn.row_factory=sqlite3.Row
        try: yield conn
        finally: conn.close()

    def snapshot(self):
        with self.read() as conn:
            candidates=[dict(r) for r in conn.execute('SELECT mc.*,t.prompt FROM memory_candidates mc JOIN tasks t ON t.id=mc.task_id ORDER BY mc.created_at')]
            reviews=[dict(r) for r in conn.execute('SELECT id,task_id,stage,decision,candidate_sha256,created_at FROM memory_reviews ORDER BY created_at')]
            holds=conn.execute("SELECT count(*) FROM constraint_holds WHERE status='pending'").fetchone()[0]
        folder = self.db.parent/'memory-outbox'
        known = {x['staged_path'] for x in candidates}
        orphans = [p.name for p in folder.glob('*.md') if str(p) not in known]
        return candidates,reviews,holds,sorted(orphans)

    @staticmethod
    def title(prompt):
        first = re.split(r'[。！？\n：]', prompt.strip(), maxsplit=1)[0]
        if len(first) < 6: first = prompt.splitlines()[0]
        return first[:36]+('…' if len(first)>36 else '')

    def item(self,x):
        if x.get('entry_type'):
            return dict(x, obsidian_url='', formal_reviews=x.get('reviews',[]), reviews=[])
        stage='delivery' if x['status'] in {'pending_delivery_review','revision_requested'} else 'final'
        obsidian='obsidian://open?vault='+quote(self.vault.name)+'&file='+quote('70_复利规则/待审队列')
        validation=x.get('experience_validation') or {}
        state=validation.get('state')
        label=LABELS.get(x['status'],x['status'])
        decisions=['approve','revise','reject'] if x['status'] in PENDING else []
        if stage=='final' and x['status'] in PENDING and validation.get('required'):
            basis_value=validation.get('validation_basis')
            basis=basis_value if isinstance(basis_value, dict) else {}
            basis_checks=basis.get('required_checks', [])
            expected_checks={'real_task_acceptance':['real_task_acceptance'],
                             'combined':['real_task_acceptance','sandbox']}.get(basis.get('route'))
            confirmation_pending=(state=='validation_basis_confirmation_required'
                and basis.get('status')=='proposed'
                and isinstance(basis_checks, list)
                and basis_checks==expected_checks)
            label={'awaiting_trial':'待隔离验证','trial_running':'隔离验证中','trial_failed':'验证未通过',
                   'application_delivery_required':'待应用或用户交付验收证据','ready_for_final':'待终审 · 验证已通过',
                   'awaiting_evidence':'待补结构化方法主张与核验类别',
                   'validation_basis_confirmation_required':'待终审 · 真实依据待确认'}.get(state,'待隔离验证')
            if validation.get('disagreement'): label='待终审 · 第二轮有分歧'
            if not validation.get('ready') and not confirmation_pending: decisions=['revise','reject']
        return {k:x[k] for k in ('task_id','status','evidence_sha256','updated_at','created_at')} | {
            'title':self.title(x['prompt']) or x['task_id'], 'prompt':x['prompt'],
            'status_label':label, 'stage':stage,'experience_validation':validation,
            'expected':{k:x[k] for k in ('status','evidence_sha256','updated_at')},'obsidian_url':obsidian,
            'allowed_decisions': decisions,
            'published_path':x.get('published_path'),
            'assessment': (validation or {}).get('assessment')}

    def _query_workflow_views(self, task_id=None):
        self.verify()
        request={'verifier':str(self.verifier),'config_path':str(self.config_path),'binding_sha256':self.binding['files_manifest_sha256'],'task_id':task_id}
        proc=subprocess.run([sys.executable,'-B',str(HERE/'workflow_query.py')],input=json.dumps(request),capture_output=True,text=True,timeout=55)
        value=json.loads(proc.stdout)
        if proc.returncode or not value.get('ok'): raise RuntimeError(value.get('error','经验验证状态读取失败'))
        return value.get('items',{})

    def workflow_views(self, task_id=None):
        if task_id is not None:
            return self._coalesce_read(('views', task_id), lambda: self._query_workflow_views(task_id))

        def load_all():
            sig = None
            try:
                sig = self._views_signature()
            except sqlite3.Error:
                sig = None
            cached = getattr(self, '_views_cache', None)
            now = time.monotonic()
            if sig is not None and cached is not None and cached[0] == sig and (now - cached[1]) < 15.0:
                return cached[2]
            items = self._query_workflow_views(None)
            draft_paths = tuple(sorted({
                str(x['draft']['path'])
                for x in (items.get('_formal') or [])
                if isinstance(x, dict) and isinstance(x.get('draft'), dict) and isinstance(x['draft'].get('path'), str)
            }))
            self._cached_formal_paths = draft_paths
            try:
                post_sig = self._views_signature()
            except (sqlite3.Error, RuntimeError):
                post_sig = None
            if sig is not None and post_sig is not None and sig[:-1] == post_sig[:-1]:
                self._views_cache = (post_sig, time.monotonic(), json.loads(json.dumps(items, ensure_ascii=False)))
            else:
                self._views_cache = None
            return items

        return self._coalesce_read(('views', None), load_all)

    def _build_state(self):
        candidates,reviews,holds,orphans=self.snapshot()
        views=self.workflow_views()
        orphans=unresolved_files(self.db.parent/'memory-outbox', orphans, views.pop('_staging', None))
        for candidate in candidates: candidate['experience_validation']=views.get(candidate['task_id'])
        return {'ok':True,'items':[self.item(x) for x in candidates if x['status'] in PENDING]+[self.item(x) for x in views.get('_formal',[]) if x['status'] not in {'approved','rejected','withdrawn'}],
                'total':len(candidates),'reviews':reviews[-30:], 'holds':holds,'orphans':orphans,
                'sync':self.sync_status,'release':self.binding.get('current_release'),
                'updated':time.strftime('%Y-%m-%d %H:%M:%S'), 'csrf':self.csrf,
                'revision':digest([(x['task_id'],x['status'],x['updated_at'],x['evidence_sha256']) for x in candidates]+reviews+[views,orphans])}

    def state(self):
        if 'workflow_views' in getattr(self, '__dict__', {}):
            return self._build_state()
        return self._coalesce_read('state', self._build_state)

    def summary(self):
        """Lightweight read-only queue summary for Overview; no body, hash or CSRF."""
        full = self.state()
        items = [
            {k: x.get(k) for k in ('task_id', 'title', 'stage', 'status', 'status_label', 'created_at', 'updated_at')}
            for x in (full.get('items') or []) if isinstance(x, dict)
        ]
        reviews = [
            {k: r.get(k) for k in ('task_id', 'stage', 'decision', 'created_at')}
            for r in (full.get('reviews') or [])[-5:] if isinstance(r, dict)
        ]
        return {
            'ok': True,
            'items': items,
            'total': full.get('total', 0),
            'holds': full.get('holds', 0),
            'reviews': reviews,
            'sync': full.get('sync'),
            'release': full.get('release'),
            'updated': full.get('updated'),
            'revision': full.get('revision'),
        }

    def detail(self,task_id):
        views=self.workflow_views(task_id)
        for x in views.get('_formal',[]):
            if x['task_id']==task_id: return self.item(x)
        with self.read() as conn:
            row=conn.execute('SELECT mc.*,t.prompt FROM memory_candidates mc JOIN tasks t ON t.id=mc.task_id WHERE mc.task_id=?',(task_id,)).fetchone()
            if row is None: raise ValueError('找不到候选')
            x=dict(row)
            reviews=[dict(r) for r in conn.execute('SELECT * FROM memory_reviews WHERE task_id=? ORDER BY created_at',(task_id,))]
        p=Path(x['staged_path']).resolve()
        p.relative_to((self.root/'.runtime/memory-outbox').resolve())
        if not p.exists(): p=p.with_suffix('.published')
        body=p.read_bytes()
        if len(body)>4*1024*1024: raise ValueError('候选过大，请使用本机审核入口')
        valid=hashlib.sha256(body).hexdigest()==x['evidence_sha256']
        x['experience_validation']=views.get(task_id)
        return self.item(x)|{'body':body.decode('utf-8'), 'hash_matches':valid,'reviews':reviews}

    def sync(self, force=False):
        with self.lock:
            candidates,reviews,holds,orphans=self.snapshot()
            metadata=[{k:x[k] for k in ('task_id','status','evidence_sha256','updated_at')} for x in candidates]
            # Pending files require validation even if the last event hash is unchanged.
            # Cache only the final projection before touching the vault or its index.
            folder = self.db.parent/'memory-outbox'
            fingerprint=digest([metadata,reviews,holds,bool(orphans)])
            if not orphans and not force and fingerprint==self.last_fingerprint and self.sync_status.get('ok'): return
            try:
                binding=self.verify()
                views=self.workflow_views()
                staging = views.pop('_staging', None)
                orphans = unresolved_files(folder, orphans, staging)
                projection = digest([metadata, reviews, holds, orphans])
                if not force and self.sync_status.get('ok') and getattr(self, '_published_view', None) == projection:
                    self.last_fingerprint = fingerprint
                    return
                for candidate in candidates: candidate['experience_validation']=views.get(candidate['task_id'])
                note=self.vault/'70_复利规则/待审队列.md'; parent=self.vault/'70_复利规则.md'
                stamp=time.strftime('%Y-%m-%d %H:%M:%S')
                pending=[x for x in candidates if x['status'] in PENDING]
                if _fast_navigation():
                    # Only the released creative fast track keeps the queue out of the
                    # note: there the local UI owns live queue state. In the shipped
                    # default (fast track closed) the note stays the dynamic mirror, so
                    # a candidate's status and evidence hash remain readable offline.
                    lines=['---','id: "review-queue"','type: "operational-view"','parent: "learning"',
                           'status: "active"','authority: false','---','',
                           '[打开小八裁决中心的实时待审队列](http://127.0.0.1:8799/#review)','']
                else:
                    lines=['---','id: "review-queue"','type: "operational-view"','parent: "learning"','status: "active"','authority: false',f'last_verified: "{stamp}"','---','','# 待审队列与裁决回执','',
                           '这是 AgentOS 数据库的动态导航镜像。审核事实以数据库及完整证据哈希为准；下表不代表长期经验。',
                           f'[打开小八裁决中心]({self.url}/) · 当前活动版本 {binding["current_release"]}',
                           f'同步时间：{stamp}；待处理 {len(pending)} 条；全部候选 {len(candidates)} 条。','',
                           '新候选和审核事件发生后自动同步。候选正文与用户意见只在本机裁决中心查看。方法类初审通过后须完成隔离试验与独立双审，再由用户终审；规则和旧流程候选保留两次人工裁决。终审发布沿用正式敏感检查及索引校验。','',
                           '## 候选索引','| 候选编号 | 状态 | 完整证据哈希 |','|---|---|---|']
                    for x in candidates:
                        lines.append(f'| [{x["task_id"]}]({self.url}/?candidate={x["task_id"]}) | {self.item(x)["status_label"]} | `{x["evidence_sha256"]}` |')
                    lines+=['','## 裁决回执','| 回执 ID | 候选编号 | 阶段 / 决定 |','|---|---|---|']
                    for x in reviews:
                        lines.append(f'| `{x["id"]}` | [{x["task_id"]}]({self.url}/?candidate={x["task_id"]}) | {x["stage"]} / {x["decision"]} |')
                    lines+=['',f'待核查：格式约束暂存 {holds} 条；未能核对登记信息的候选文件 {len(orphans)} 个。',
                            '孤儿文件不自动补成候选，不参与裁决。','']
                with publication_lock(self.root/'.runtime'):
                    if any(p.is_symlink() or p.resolve()!=p or
                           (p.exists() and (not p.is_file() or p.stat().st_nlink!=1)) for p in (note,parent)):
                        raise RuntimeError('待审导航目标不安全')
                    content=parent.read_text(); link='[[70_复利规则/待审队列]]'
                    if content.count(link)>1: raise RuntimeError('待审队列父链接重复')
                    if link not in content: atomic(parent,content.rstrip()+'\n- '+link+'\n')
                    navigation='\n'.join(lines)
                    if not note.exists() or note.read_text()!=navigation:
                        atomic(note,navigation)
                    script=Path(binding['release_dir'])/'agentos/scripts/build_knowlp_index.py'
                    ledger=self.root/'.runtime/memory-retained/retained-objects.jsonl'
                    args=[sys.executable,str(script),'--vault',str(self.vault),'--graph-dir',str(self.graph),
                          '--retained-ledger',str(ledger)]
                    verify=args+['--verify']
                    if subprocess.run(verify,capture_output=True,text=True,timeout=60).returncode:
                        for command in (args,verify):
                            result=subprocess.run(command,capture_output=True,text=True,timeout=60)
                            if result.returncode: raise RuntimeError('第二大脑索引校验失败')
                    # Independently confirm the index really contains the canonical page.
                    meta=json.loads((self.graph/'meta_index.json').read_text())
                    if '70_复利规则/待审队列.md' not in json.dumps(meta,ensure_ascii=False):
                        raise RuntimeError('索引缺少待审队列原文引用')
                self._published_view=projection
                self.last_fingerprint=fingerprint
                self.sync_status={'ok':True,'state':'synced','at':stamp,'pending':len(pending),'note':str(note),'index_sha256':hashlib.sha256((self.graph/'meta_index.json').read_bytes()).hexdigest()}
            except Exception as exc:
                self.sync_status={'ok':False,'state':'retry_pending','error':str(exc),'at':time.strftime('%Y-%m-%d %H:%M:%S')}
            atomic(self.runtime/'sync-status.json',json.dumps(self.sync_status,ensure_ascii=False,indent=2))

    @staticmethod
    def receipt(conn, task_id, marker):
        row=conn.execute('SELECT id FROM memory_reviews WHERE task_id=? AND instr(note,?)>0',(task_id,marker)).fetchone()
        if row: return row
        for event in conn.execute("SELECT event_id,payload_json FROM events WHERE event_type='memory.formal_decided' ORDER BY sequence DESC"):
            value=json.loads(event['payload_json'])
            if value.get('request_id')==task_id and marker in value.get('note',''): return {'id':event['event_id']}
        return None

    def decide(self,request):
        batch=request.get('id'); entries=request.get('items')
        uuid.UUID(batch)
        if not isinstance(entries,list) or not 1<=len(entries)<=100: raise ValueError('裁决清单为空或过大')
        ids=set()
        for x in entries:
            uuid.UUID(x['task_id'])
            if x['task_id'] in ids: raise ValueError('同一候选不能在一次清单中出现两次')
            ids.add(x['task_id'])
            if x.get('decision') not in {'approve','revise','reject'} or x.get('stage') not in {'delivery','final'}: raise ValueError('无效裁决')
            if not isinstance(x.get('note',''),str) or len(x.get('note',''))>3500: raise ValueError('意见不得超过 3500 字')
            if x['decision']!='approve' and not x.get('note','').strip(): raise ValueError('修改或不采用需要填写意见')
            if set(x.get('expected',{}))!={'status','updated_at','evidence_sha256'}: raise ValueError('缺少完整候选版本')
        with self.lock:
            binding=self.verify(); request_hash=digest(request)
            with contextlib.closing(sqlite3.connect(self.journal_path)) as conn, conn:
                previous=conn.execute('SELECT * FROM submissions WHERE id=?',(batch,)).fetchone()
                if previous:
                    if previous[1]!=request_hash: raise ValueError('同一提交编号不能改变裁决内容')
                    if previous[3]: return json.loads(previous[3])|{'replayed':True,'sync':self.sync_status}
                else:
                    conn.execute('INSERT INTO submissions VALUES(?,?,?,?,?)',(batch,request_hash,json.dumps(request,ensure_ascii=False),None,time.time()))
            results=[]
            for x in entries:
                marker=f'[裁决中心:{batch}:{x["task_id"]}]'
                with self.read() as conn:
                    seen=self.receipt(conn,x['task_id'],marker)
                if seen:
                    # Never repeat publication side effects after a lost response.
                    current=self.detail(x['task_id'])
                    results.append({'task_id':x['task_id'],'ok':False,'recorded':True,'review_id':seen['id'],'status':current['status'],'recovered':True,'error':'已找到审核记录，未重复执行；上次完整回执缺失，请核对发布与后续处理状态'})
                    continue
                try:
                    detail=self.detail(x['task_id'])
                    if detail['expected']!=x['expected'] or detail['stage']!=x['stage'] or x['decision'] not in detail['allowed_decisions'] or (not detail['hash_matches'] and not (detail.get('entry_type')=='reuse_change' and x['decision']=='reject')):
                        raise ValueError('候选已变化或证据不一致，请刷新后重新确认')
                    packet=dict(x);packet['entry_type']=detail.get('entry_type');packet['note']=x.get('note','').strip()+'\n'+marker
                    action={'verifier':str(self.verifier),'config_path':str(self.config_path),'binding_sha256':binding['files_manifest_sha256'],'packet':packet}
                    proc=subprocess.run([sys.executable,str(HERE/'review_action.py')],input=json.dumps(action,ensure_ascii=False),capture_output=True,text=True,timeout=240)
                    response=json.loads(proc.stdout)
                    with self.read() as conn:
                        receipt=self.receipt(conn,x['task_id'],marker)
                    current=self.detail(x['task_id'])
                    results.append({'task_id':x['task_id'],'ok':response['exit_code']==0,'recorded':bool(receipt),'review_id':receipt['id'] if receipt else None,'status':'published' if current.get('entry_type')=='reuse_change' and current['status']=='approved' and response['result'].get('path') else current['status'],'result':response['result']})
                except Exception as exc:
                    with self.read() as conn:
                        receipt=self.receipt(conn,x['task_id'],marker)
                    results.append({'task_id':x['task_id'],'ok':False,'recorded':bool(receipt),'review_id':receipt['id'] if receipt else None,'error':str(exc)})
            self.sync(force=True)
            response={'id':batch,'ok':all(x['ok'] for x in results),'items':results,'sync':self.sync_status}
            with contextlib.closing(sqlite3.connect(self.journal_path)) as conn, conn:
                conn.execute('UPDATE submissions SET result=? WHERE id=?',(json.dumps(response,ensure_ascii=False),batch))
            return response

    def delivery_detail(self, task_id=None, version=None):
        self.verify()
        request={'verifier':str(self.verifier),'config_path':str(self.config_path),
                 'binding_sha256':self.binding['files_manifest_sha256'],
                 'delivery_query':True,'delivery_task_id':task_id,'delivery_version':version}
        proc=subprocess.run([sys.executable,'-B',str(HERE/'workflow_query.py')],input=json.dumps(request),capture_output=True,text=True,timeout=55)
        value=json.loads(proc.stdout)
        if proc.returncode or not value.get('ok'): raise ValueError(value.get('error','交付状态读取失败'))
        return value['delivery']

    def deliver(self, request):
        # Called only by Handler.do_POST after its local Origin and CSRF checks.
        # user_selected binds this explicit action; it is never supplied by GET.
        if request.get('user_selected') is not True: raise ValueError('需要本次明确选择交付或撤回')
        with self.lock:
            binding=self.verify()
            packet=dict(request,operation='task_delivery')
            action={'verifier':str(self.verifier),'config_path':str(self.config_path),
                    'binding_sha256':binding['files_manifest_sha256'],'packet':packet}
            proc=subprocess.run([sys.executable,'-B',str(HERE/'review_action.py')],input=json.dumps(action,ensure_ascii=False),capture_output=True,text=True,timeout=55)
            result=json.loads(proc.stdout)
            return result['result']

    def watch(self):
        # Database metadata changes trigger writes; idle polling never rewrites notes.
        while True:
            try: self.sync()
            except Exception as exc: self.sync_status={'ok':False,'state':'retry_pending','error':str(exc)}
            time.sleep(3 if self.sync_status.get('ok') else 30)

class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    @property
    def center(self): return self.server.center
    def respond(self,status,payload,kind='application/json; charset=utf-8'):
        body=(json.dumps(payload,ensure_ascii=False).encode() if kind.startswith('application/json') else payload)
        self.send_response(status); self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Frame-Options','SAMEORIGIN')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'")
        self.end_headers();self.wfile.write(body)
    def safe_host(self):
        return self.headers.get('Host') in {f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'} and self.headers.get('Sec-Fetch-Site')!='cross-site'
    def do_GET(self):
        if not self.safe_host(): return self.respond(403,{'error':'仅允许本机同源访问'})
        path=urlparse(self.path)
        try:
            if path.path=='/': return self.respond(200,(HERE/'index.html').read_bytes(),'text/html; charset=utf-8')
            if path.path=='/app.js': return self.respond(200,(HERE/'app.js').read_bytes(),'text/javascript; charset=utf-8')
            if path.path=='/api/deliveries': return self.respond(200,self.center.delivery_detail())
            if path.path=='/api/delivery':
                q=parse_qs(path.query)
                return self.respond(200,self.center.delivery_detail(q['id'][0], q.get('version',[None])[0]))
            if path.path=='/api/health': return self.respond(200,self.center.health_status())
            if path.path=='/api/summary': return self.respond(200,self.center.summary())
            if path.path=='/api/state': return self.respond(200,self.center.state())
            if path.path=='/api/candidate': return self.respond(200,self.center.detail(parse_qs(path.query)['id'][0]))
            return self.respond(404,{'error':'not found'})
        except Exception as exc: return self.respond(503,{'ok':False,'error':str(exc)})
    def do_POST(self):
        allowed={f'http://127.0.0.1:{self.server.server_port}',f'http://localhost:{self.server.server_port}'}
        if not self.safe_host() or self.headers.get('Origin') not in allowed or not secrets.compare_digest(self.headers.get('X-Review-CSRF',''),self.center.csrf):
            return self.respond(403,{'ok':False,'error':'请从本机裁决中心确认提交'})
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0<length<=1024*1024 or not self.headers.get('Content-Type','').startswith('application/json'): raise ValueError('无效请求')
            data=json.loads(self.rfile.read(length))
            if self.path=='/api/delivery': return self.respond(200,self.center.deliver(data))
            if self.path=='/api/decisions': return self.respond(200,self.center.decide(data))
            if self.path=='/api/sync':
                self.center.sync(force=True);return self.respond(200,self.center.sync_status)
            return self.respond(404,{'error':'not found'})
        except (ValueError,KeyError,TypeError) as exc: return self.respond(400,{'ok':False,'error':str(exc)})
        except Exception as exc: return self.respond(503,{'ok':False,'error':str(exc)})

class Server(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=True

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=8797);parser.add_argument('--sync-once',action='store_true')
    # One config for every consumer: the service passes the same file the worker and the entrypoint use.
    parser.add_argument('--config',default=os.environ.get('XIAOBA_CONFIG') or None);args=parser.parse_args()
    os.umask(0o077)
    center=Center(port=args.port,config_path=args.config);center.verify();center.sync(force=True)
    if args.sync_once:
        print(json.dumps(center.sync_status,ensure_ascii=False));return
    server=Server(('127.0.0.1',args.port),Handler);server.center=center
    threading.Thread(target=center.watch,daemon=True).start()
    print(f'Review center listening on {center.url}',flush=True);server.serve_forever()
if __name__=='__main__': main()
