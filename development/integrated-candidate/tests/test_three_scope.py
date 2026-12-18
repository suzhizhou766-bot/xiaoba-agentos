"""Three scoped changes. No installed UI, live store or external resources."""
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from xiaoba_agentos import review_ui_install as ui, value_scoring as sc
from xiaoba_agentos.store import EventStore

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent/'review-ingress'))
from xiaoba_review.review_store import ReviewStore, parse_manual_receipt
from xiaoba_review.resource_agy import parse_review_receipt


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


server = module('staged_center', ui.ASSETS/'server.py')
workflow = module('staged_workflow', ui.ASSETS/'workflow_query.py')
pf = module('staged_preflight', ROOT/'scripts/release_preflight.py')


class QueueCases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.folder = base/'memory-outbox'
        self.store = EventStore(base/'test.sqlite')
        self.store.initialize()
        with patch('xiaoba_agentos.workday_ledger.refresh_after_write'):
            self.item = self.store.create_authored_candidate('TEST pending', 'TEST evidence', self.folder, author='TEST')
        with self.store.read_only() as db:
            self.rows = workflow.staging_rows(db)
        self.p = Path(self.item['staged_path'])
        self.names = [self.p.name]

    def test_public_state_real_store_new_file_and_tamper(self):
        center = server.Center.__new__(server.Center)
        center.db = self.store.path
        center.workflow_views = lambda: {'_staging': self.rows}
        center.sync_status, center.binding, center.csrf = {}, {}, ''
        before = center.state()
        self.assertEqual((0, [], []), (before['total'],before['items'],before['orphans']))
        (self.folder/'other.md').write_text('TEST')
        self.assertEqual(['other.md'], center.state()['orphans'])
        self.p.write_text('edited')
        after = center.state()
        self.assertEqual(sorted(['other.md', *self.names]),after['orphans'])
        self.assertNotEqual(before['revision'], after['revision'])
        self.assertIsNone(self.store.get_memory_candidate(self.item['task_id']))

    def test_missing_conflicting_and_unsafe(self):
        row, = self.rows
        for defect in ['task_id','candidate_sha256','staged_path','queue_status']:
            self.assertEqual(self.names,server.unresolved_files(self.folder,self.names,[dict(row, **{defect:'other'})]))
        for rs in (None, [], [row,row], [row,dict(row,queue_status='blocked_event')], [None]):
            self.assertEqual(self.names,server.unresolved_files(self.folder,self.names,rs))
        symlink = self.folder/'linked.md'
        symlink.symlink_to(self.p)
        self.assertIsNone(server.regular_digest(self.folder,symlink.name))
        self.assertIsNone(server.regular_digest(self.folder,'../test.sqlite'))

    def test_broken_chain_keeps_visible(self):
        with self.store.connect() as db:
            db.execute("UPDATE events SET event_hash='wrong' WHERE sequence=(SELECT max(sequence) FROM events)")
        with self.store.read_only() as db:
            self.assertIsNone(workflow.staging_rows(db))
        self.assertEqual(self.names,server.unresolved_files(self.folder,self.names,None))


    def test_pending_rechecks_chain_before_projection_cache(self):
        import threading
        center = server.Center.__new__(server.Center)
        center.lock = threading.RLock()
        center.db = self.store.path
        center.snapshot = lambda: ([], [], 0, self.names)
        center.verify = lambda: {}
        center.sync_status = {'ok':True}
        center.last_fingerprint = server.digest([[], [], 0, True])
        center._published_view = server.digest([[], [], 0, []])
        with patch.object(server.Center,'workflow_views',return_value={'_staging':self.rows}) as call:
            center.sync()
            call.assert_called_once()
        self.assertTrue(center.sync_status['ok'])
        with patch.object(server.Center,'workflow_views',return_value={'_staging':None}), \
                patch.object(server,'unresolved_files', wraps=server.unresolved_files) as unresolved:
            center._published_view = server.digest([[], [], 0, self.names])
            center.sync()
            unresolved.assert_called_once_with(self.folder,self.names,None)


class ReceiptCases(unittest.TestCase):
    def test_parsers_and_decision(self):
        card = {'receipt_contract': {'version':2}, 'evidence_refs':[{'ref':'E1'}]}
        for word in ('无','NONE','none',' Null ', '', '  ', 'X1', '无锡-1'):
            expected = word if word in ('X1','无锡-1') else None
            meta={'适用条件':'TEST','审查结论':'PASS','审查类型':'new_experience','评分':'3','重复经验':word}
            raw = '<!-- receipt:a -->\n'+'\n'.join(k+'：'+v for k,v in meta.items())+'\n证据引用：E1\n---\nTEST actual evidence\n<!-- done:a -->'
            value = dict(metadata=meta,body='TEST actual evidence',status='completed',evidence_refs=['E1'])
            rows = [sc.from_body('a',raw),sc.from_body('a',json.dumps(dict(score=3,duplicate_of=word))),
                    parse_manual_receipt(raw,'a',card),ReviewStore._file_receipt_fields(card,value),
                    parse_review_receipt(value,card,{})]
            for row in rows:
                self.assertEqual(expected,row['duplicate_of'])
                votes = [dict(row, reviewer_id='a'),dict(reviewer_id='b',score=3)]
                result = sc.decide(votes)
                self.assertEqual('discard' if expected is None else 'initial_review',result['decision'])
                self.assertIs(result['human_approval'],False)

    def test_aliases_same_id_conflicts_and_invalid_structured(self):
        from xiaoba_review.resource_stdio import JsonStdioResource
        from xiaoba_review.resource_agy import ReviewReceiptError
        card = {'receipt_contract': {'version':2}, 'evidence_refs':[{'ref':'E1'}], 'card_digest':'test'}
        for key in ('duplicate_of','与已有经验重复','重复经验','DUPLICATE_OF'):
            for ref in ('X1','无'):
                meta = {'适用条件':'TEST','审查结论':'PASS','审查类型':'new_experience','评分':'3',key:ref}
                raw = '<!-- receipt:a -->\n'+'\n'.join(k+'：'+v for k,v in meta.items())+'\n证据引用：E1\n---\nTEST actual evidence\n<!-- done:a -->'
                v = dict(metadata=meta,body='TEST actual evidence',status='completed',evidence_refs=['E1'])
                entry = JsonStdioResource.__new__(JsonStdioResource)
                entry.call = lambda _: {key:ref, 'card_digest':'test','score':3}
                for item in (sc.from_body('a',raw),sc.from_body('a', json.dumps({key:ref,'score':3})),
                             parse_manual_receipt(raw,'a',card),ReviewStore._file_receipt_fields(card,v),
                             parse_review_receipt(v,card,{}),entry.run(card)):
                    self.assertEqual('X1' if ref=='X1' else None,item.get('duplicate_of'))
                    self.assertEqual('initial_review' if ref=='X1' else 'discard',
                        sc.decide([dict(item,reviewer_id='a'),dict(reviewer_id='b',score=3)])['decision'])
        self.assertEqual('X1',sc.duplicate_fields({'duplicate_of':' X1', '重复经验':'X1'}))
        meta.update({'duplicate_of':'X1', '重复经验':'无'})
        with self.assertRaises(ValueError):
            parse_manual_receipt(raw.replace('证据引用：','duplicate_of：X1\n证据引用：'),'a',card)
        with self.assertRaises(ValueError):
            ReviewStore._file_receipt_fields(card,v)
        with self.assertRaises(ReviewReceiptError):
            parse_review_receipt(v,card,{})
        with self.assertRaises(sc.ConflictingValueReceipt):
            sc.from_body('a','score:3\n与已有经验重复:无\nduplicate_of:X1')
        with patch.object(sc,'requires_value_receipt',return_value=True):
            for wrong in ([], 42, True, 'X'*513):
                self.assertIn('重复经验',sc.value_receipt_problem({}, {'duplicate_of':wrong}))

    def test_boundaries_and_conflicts(self):
        for pair, reason in [((4,8),'disagreement'),((6,6),'average'),((3,3),'below_threshold')]:
            votes = [dict(reviewer_id=k,score=v,duplicate_of='无') for k,v in zip('ab',pair)]
            self.assertEqual(reason,sc.decide(votes)['reason'])
        with self.assertRaises(sc.ConflictingValueReceipt):
            sc.from_body('a','评分：3\n重复经验：无\n重复经验：X1')
        for wrong in ([], True, 0,'X'*513):
            with self.assertRaises(ValueError):
                sc.duplicate_reference(wrong)
        with self.assertRaises(ValueError):
            sc.decide([votes[0],votes[0]])


# ---------------------------------------------------------------------------
# joined20（并跑前兼容候选 / 本工位严格 5 项变化面）：受管 UI 安装集 17 -> 20 的 InterfaceCases（替换版）
#
# 装载边界：整段替换 tests/test_three_scope.py 从 `class InterfaceCases` 到文件结尾
# （v1.6.30 原片段第 164 行起）。本片段自身不含 import，只使用模块级已有的
# json / Path / tempfile / unittest / ui / pf / ROOT。
#
# 依赖夹具（由 Codex 装入完整开发树；本片段只读）：
#   ROOT/tests/fixtures/review-ui-v1.6.30.json                   前驱 v1.6.30 的 17 项 rows
#   ROOT/tests/fixtures/review-ui-v1.6.31.json                   首发 20 项，冻结 17 -> 20 过渡
#   ROOT/tests/fixtures/review-ui-v1.6.29.json
#   ROOT/tests/fixtures/review-ui-v1.6.28.json
#   ROOT/tests/fixtures/review-ui-v1.6.27.json
#   ROOT/tests/fixtures/v1630/monitor_core/modules/backends.py   v1.6.30 包内 monitor backends 源字节
#   候选侧：ui.ASSETS/manifest.json（20 项）以及 ui.resolve_asset_path 能解析到的 20 个资产文件
#
# 定稿 API（合并版）：ui.TARGETS / LEGACY_MANAGED_TARGETS / TRANSITION_ADDED_TARGETS /
# MANAGED_TRANSITION / MONITOR_ASSET_SOURCES / sha / resolve_asset_path /
# validate_transition_manifest / check_transition_before_policy；
# pf.verify_ui_lineage_edges / verify_ui_edges / check_ui_lineage / _new_report /
# check_ui_manifest / check_projection_registry_agreement。
#
# 历史变化面（v1.6.31 固定 5 项，仍独立验收）；当前发布另验 20 -> 20，不复用过渡策略。
# 5 项 = 3 个换字节的续存项（xiaoba-monitor.html、xiaoba_monitor.py、monitor_system.py）
#        + 2 个新增且字节变化的项（monitor_portal.py、monitor_sfx.py：两者前驱确实缺失，before 必须 null）。
# monitor_system.py 进变化面的原因不变：9878 的 CSP 白名单里内置了 monitor-sfx.js 路由，
# monitor_core/modules/system.py 必须换字节（before = 前驱 after，after = 新字节）。
# 另两项在本阶段**不换字节**：原 KeyPool 仍由原模块提供，monitor-keypool.js 逐字不变；
# monitor_backends.py 仍是清单新增项（before_policy = bound_predecessor_source，绑定真实前驱包内字节），
# 但内容不变 → before == after == 真实前驱绑定摘要。两者都落进“另 15 项一字节不变”的补集。
# 拆包后的 7 项变化面（多出 monitor-keypool.js、monitor_backends.py 两处换字节）归另一工位；
# 本工位不产出 7 项，也**不接受 5/7 二选一**：本片段保留完整原类与七个用例，
# 一处不删、一条绑定不弱化，只是把变化面与 backends 自证反例改写成并跑前的真实形状。
# 门户在并跑前仅登记候命：TARGETS / TRANSITION_ADDED_TARGETS / 清单行 / 资产字节照常受校验，
# 是否已激活不由本片段判定（安装事务与运行时行为由别的测试负责，这里只做清单与摘要链校验）。
#
# 临时结构（2026-12-16 用户追加口径）：**不用** tempfile.TemporaryDirectory（会自动删）。
# 所有合成前驱包落在 ROOT/joined20/_artifacts/t3/<mkdtemp 唯一运行名>/ 下**保留**，
# 装进真实树后也一个文件都不删（片段内无 unlink / rmtree / remove / rmdir 调用，
# 也没有任何“跑完复原”的删除动作——每个反例造自己的目录）。
# 运行根：实例属性 artifact_root（= .../joined20/_artifacts/t3），每次 _scratch() 的
# 唯一运行名记在 self.artifact_paths 里，供 verify_interface_cases.py 回报。
# 只有 ROOT 下真的有 joined20/ 时才写工位目录（本地/合成整树）；真实开发树里没有该
# 目录，就退到系统临时目录的同名形状（joined20/_artifacts/t3），同样不删、不污染工程。
#
# 只读夹具；本片段不调用 ui.run(..., apply=True)：安装事务由别的测试负责，这里只做
# 清单与摘要链校验。
# ---------------------------------------------------------------------------
class InterfaceCases(unittest.TestCase):
    UI_MANIFEST_RELATIVE = 'src/xiaoba_agentos/review_ui_assets/manifest.json'
    ARTIFACT_RELATIVE = 'joined20/_artifacts/t3'
    BACKENDS_SOURCE_REL = 'src/xiaoba_monitor_shared/monitor_core/modules/backends.py'
    BACKENDS_ASSET_REL = 'src/xiaoba_agentos/review_ui_assets/monitor_backends.py'
    PORTAL_ASSET_REL = 'src/xiaoba_agentos/review_ui_assets/monitor_portal.py'
    PORTAL_SOURCE_REL = 'src/xiaoba_monitor_shared/monitor_core/modules/portal.py'
    SFX_ASSET_REL = 'src/xiaoba_agentos/review_ui_assets/monitor_sfx.py'
    SFX_SOURCE_REL = 'src/xiaoba_monitor_shared/monitor_core/modules/sfx.py'
    BACKENDS_FIXTURE = 'tests/fixtures/v1630/monitor_core/modules/backends.py'
    FIXTURE = 'tests/fixtures/review-ui-v{}.json'
    ADDITIONS = ('monitor_backends.py', 'monitor_portal.py', 'monitor_sfx.py')
    # 并跑前固定 5 项变化面（3 个换字节续存项 + portal/sfx 两个新增项；见文件头注释）。
    CHANGED_ASSETS = {'xiaoba-monitor.html', 'xiaoba_monitor.py', 'monitor_system.py',
                      'monitor_portal.py', 'monitor_sfx.py'}
    # 本阶段仍由原模块提供、必须逐字不变的资产（拆包后才换字节，归另一工位）。
    UNCHANGED_IN_THIS_STAGE = ('monitor-keypool.js', 'monitor_backends.py')

    def setUp(self):
        self.old = json.loads((ROOT / self.FIXTURE.format('1.6.30')).read_text(encoding='utf-8'))['files']
        frozen = (ROOT / self.FIXTURE.format('1.6.31')).read_bytes()
        # SHA-256 recorded in the v1.6.31 immutable release's FILES.sha256.
        self.assertEqual('1f5d2a2bac06ef0ae585351c77ce50f50260a8b2a1cd3640443b66c6145992f4', ui.sha(frozen))
        self.new = json.loads(frozen)['files']
        self.artifact_paths = []
        self.artifact_root = self._artifact_root()
        # 合成前驱包：只给 backends 的 bound_predecessor_source 绑定用（真实 v1.6.30 包内字节）。
        # portal / sfx 的两处“前驱从未发货”证据（源投影 + 原安装位置）一律不建：
        # 清单里没有这两个键，包里也没有这两个文件。
        self.backends_fixture = (ROOT / self.BACKENDS_FIXTURE).read_bytes()
        self.predecessor_base, self.predecessor_files = self._predecessor_package()

    # -- 保留式合成结构（只写 joined20/_artifacts/t3 或系统临时目录，从不删除） ----
    def _artifact_root(self):
        """临时结构的父目录：工位里就落 joined20/_artifacts/t3，真实树里退到系统临时目录。"""
        if (ROOT / 'joined20').is_dir():
            base = ROOT / self.ARTIFACT_RELATIVE
        else:
            base = Path(tempfile.gettempdir()) / 'joined20' / '_artifacts' / 't3'
        base.mkdir(parents=True, exist_ok=True)
        return base

    def _scratch(self):
        """新建一个**保留**的唯一运行目录；名字由 mkdtemp 保证唯一，跑完不删。"""
        run = Path(tempfile.mkdtemp(prefix='run-', dir=str(self.artifact_root)))
        self.artifact_paths.append(run)
        return run

    def _write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding='utf-8')
        return path

    def _predecessor_package(self, *, extra_files=(), extra_keys=()):
        """造一棵只含 backends 源文件的前驱包，返回 (根, SOURCE_MANIFEST files 映射)。

        extra_files 写进包里（证明“前驱已经发货”），extra_keys 登记进清单（证明“清单已列”），
        两者互不代替；每个反例用各自的新目录，不做“改完再复原”的删除动作。
        """
        base = self._scratch() / 'agentos'
        self._write(base / self.BACKENDS_SOURCE_REL, self.backends_fixture)
        files = {self.BACKENDS_SOURCE_REL: ui.sha(self.backends_fixture)}
        for rel in extra_files:
            self._write(base / rel, b'# stale predecessor file\n')
        for rel in extra_keys:
            files[rel] = 'b' * 64
        return base, files

    # -- 行操作（只改副本，绝不污染后续用例） -----------------------------------
    def _copy_rows(self, rows):
        return [dict(row) for row in rows]

    def _row(self, rows, asset):
        return next(row for row in rows if row['asset'] == asset)

    def _candidate(self, asset, **changes):
        """self.new 的独立副本（只改一行），用于负例。"""
        rows = self._copy_rows(self.new)
        self._row(rows, asset).update(changes)
        return rows

    def _edges(self, previous=None, proposed=None, predecessor_files=None, predecessor_base=None):
        """走正式 17 -> 20 校验器，缺省参数全部指向本 setUp 的合成前驱。"""
        return pf.verify_ui_lineage_edges(
            self.old if previous is None else previous,
            self.new if proposed is None else proposed,
            predecessor_files=self.predecessor_files if predecessor_files is None else predecessor_files,
            predecessor_base=self.predecessor_base if predecessor_base is None else predecessor_base)

    def _predecessor_project(self, project=None, *, rows=None, ui_version=1, bind_ui_manifest=True,
                             bind_backends=True, release_path='sample', version='1.6.30',
                             write_index=True):
        """造一棵 `.runtime/releases/<path>/agentos` 前驱包，返回 (project, SOURCE_MANIFEST sha256)。

        结构按 check_ui_lineage 的加载要求：index.json 指活动版本；SOURCE_MANIFEST 绑定
        UI 清单与 backends；UI 清单必须带 `version: 1`。portal / sfx 的键与文件都不建。
        """
        project = self._scratch() if project is None else project
        releases = project / '.runtime' / 'releases'
        base = releases / release_path / 'agentos'
        payload = {'version': ui_version, 'files': self.old if rows is None else rows}
        ui_manifest = self._write(base / self.UI_MANIFEST_RELATIVE, json.dumps(payload))
        backends = self._write(base / self.BACKENDS_SOURCE_REL, self.backends_fixture)
        files = {}
        if bind_backends:
            files[self.BACKENDS_SOURCE_REL] = ui.sha(backends.read_bytes())
        if bind_ui_manifest:
            files[self.UI_MANIFEST_RELATIVE] = ui.sha(ui_manifest.read_bytes())
        source = self._write(base / 'SOURCE_MANIFEST.json', json.dumps({'files': files}))
        if write_index:
            self._write(releases / 'index.json', json.dumps({
                'current_release': version,
                'releases': [{'path': release_path, 'version': version}]}))
        return project, ui.sha(source.read_bytes())

    # -- 17 -> 20 正式过渡 + 注册表契约 -----------------------------------------
    def test_historical_asset_transition(self):
        # 注册表契约（combined_20/SPEC.md §1 + joined20/_specs/JOINED20.md §1）：
        # 20 项目标、17 项冻结前驱、17 条 monitor 单一源、三项新增、过渡形状 (17, 20)。
        self.assertEqual((17, 20), ui.MANAGED_TRANSITION)
        self.assertEqual(17, len(ui.LEGACY_MANAGED_TARGETS))
        self.assertEqual(20, len(ui.TARGETS))
        self.assertEqual(17, len(ui.MONITOR_ASSET_SOURCES))
        self.assertEqual(17, len(self.old))
        self.assertEqual(20, len(self.new))
        # 实现按 sorted 返回新增项，不依赖清单行序。
        self.assertEqual(list(self.ADDITIONS), sorted(ui.TRANSITION_ADDED_TARGETS))

        # 三项新增各自的绑定契约：target 与 TARGETS 一致，策略与缺失证据固定。
        backends_spec = ui.TRANSITION_ADDED_TARGETS['monitor_backends.py']
        self.assertEqual('bound_predecessor_source', backends_spec['before_policy'])
        self.assertEqual(ui.TARGETS['monitor_backends.py'], backends_spec['target'])
        self.assertEqual((self.BACKENDS_SOURCE_REL,), tuple(backends_spec['predecessor_source_keys']))
        self.assertEqual((self.BACKENDS_ASSET_REL,), tuple(backends_spec['predecessor_absent_keys']))
        self.assertEqual((self.BACKENDS_ASSET_REL,), tuple(backends_spec['predecessor_absent_files']))
        for asset, asset_rel, source_rel in (('monitor_portal.py', self.PORTAL_ASSET_REL, self.PORTAL_SOURCE_REL),
                                             ('monitor_sfx.py', self.SFX_ASSET_REL, self.SFX_SOURCE_REL)):
            spec = ui.TRANSITION_ADDED_TARGETS[asset]
            self.assertEqual('must_be_null', spec['before_policy'])
            self.assertEqual(ui.TARGETS[asset], spec['target'])
            self.assertEqual((), tuple(spec['predecessor_source_keys']))
            self.assertEqual((asset_rel, source_rel), tuple(spec['predecessor_absent_keys']))
            self.assertEqual((asset_rel, source_rel), tuple(spec['predecessor_absent_files']))
            self.assertEqual(asset_rel, spec['candidate_projection'])

        # 真实 17 -> 20：17 项续存逐行摘要链 + 三项新增绑定到合成前驱包。
        edges = self._edges()
        self.assertEqual('17->20', edges['mode'])
        self.assertEqual((17, 20), (edges['from'], edges['to']))
        self.assertEqual(17, edges['carried'])
        self.assertEqual(20, edges['verified_count'])
        self.assertEqual(list(self.ADDITIONS), edges['additions'])

        # 17 -> 20 的精确变化面：本工位固定 5 项（并跑前，不含拆包后才换字节的两项）。
        changed = {row['asset'] for row in self.new
                   if row['before_sha256'] != row['after_sha256']}
        self.assertEqual(self.CHANGED_ASSETS, changed)
        self.assertEqual(5, len(changed))
        # 5 项的构成也钉死：3 个换字节续存项 + 2 个前驱缺失的新增项，一处不多、一处不少。
        self.assertEqual({'xiaoba-monitor.html', 'xiaoba_monitor.py', 'monitor_system.py'},
                         changed & set(ui.LEGACY_MANAGED_TARGETS))
        self.assertEqual({'monitor_portal.py', 'monitor_sfx.py'},
                         changed & set(ui.TRANSITION_ADDED_TARGETS))
        # 并跑前仍由原模块提供的两项必须逐字不变（KeyPool 走原模块，backends 内容不变）。
        for asset in self.UNCHANGED_IN_THIS_STAGE:
            with self.subTest(stage='unchanged before the split', asset=asset):
                self.assertNotIn(asset, changed)
                unchanged_row = self._row(self.new, asset)
                self.assertEqual(unchanged_row['before_sha256'],
                                 unchanged_row['after_sha256'], asset)
        # 纠正点单独钉住：monitor_system.py 是**续存项**，before 必须等于前驱 after，
        # 只是字节因 CSP 内置 monitor-sfx.js 路由而变（不是新增项，也不是没变）。
        system_row = self._row(self.new, 'monitor_system.py')
        self.assertEqual(self._row(self.old, 'monitor_system.py')['after_sha256'],
                         system_row['before_sha256'])
        self.assertNotEqual(system_row['before_sha256'], system_row['after_sha256'])
        self.assertIn('monitor_system.py', ui.LEGACY_MANAGED_TARGETS)
        self.assertNotIn('monitor_system.py', ui.TRANSITION_ADDED_TARGETS)
        # 其余 15 项（14 个未换字节的续存项 + 内容不变的 monitor_backends.py）一个字节都不该变。
        unchanged = {row['asset'] for row in self.new
                     if row['before_sha256'] == row['after_sha256']}
        self.assertEqual(set(ui.TARGETS) - self.CHANGED_ASSETS, unchanged)
        self.assertEqual(15, len(unchanged))
        self.assertEqual(set(), changed & unchanged)
        self.assertEqual(20, len(changed | unchanged))
        # KeyPool 并跑前仍由原模块提供：逐字不变，before 必须等于前驱 after，且仍是续存项。
        keypool_row = self._row(self.new, 'monitor-keypool.js')
        self.assertEqual(self._row(self.old, 'monitor-keypool.js')['after_sha256'],
                         keypool_row['before_sha256'])
        self.assertIn('monitor-keypool.js', ui.LEGACY_MANAGED_TARGETS)
        self.assertNotIn('monitor-keypool.js', ui.TRANSITION_ADDED_TARGETS)

        # 新增项的 before：portal / sfx 显式 null，backends 等于前驱 SOURCE_MANIFEST 摘要。
        self.assertIsNone(self._row(self.new, 'monitor_portal.py')['before_sha256'])
        self.assertIsNone(self._row(self.new, 'monitor_sfx.py')['before_sha256'])
        backends_row = self._row(self.new, 'monitor_backends.py')
        self.assertEqual(self.predecessor_files[self.BACKENDS_SOURCE_REL],
                         backends_row['before_sha256'])
        # 并跑前 backends 绑定真实包内字节且内容不变：before == after == 前驱绑定摘要；
        # 它仍是新增项（不是续存项），只是这一阶段不换字节。
        self.assertEqual(backends_row['before_sha256'], backends_row['after_sha256'])
        self.assertEqual(ui.sha(self.backends_fixture), backends_row['after_sha256'])
        self.assertIn('monitor_backends.py', ui.TRANSITION_ADDED_TARGETS)
        self.assertNotIn('monitor_backends.py', ui.LEGACY_MANAGED_TARGETS)

        # 结构校验 + 策略校验各自成立（策略是 17 -> 20 专属，prepare 不得调用）。
        self.assertTrue(ui.validate_transition_manifest(self.new))
        self.assertTrue(ui.check_transition_before_policy(self.new))

    def test_shipped_manifest_chains_to_v1632_and_matches_all_current_assets(self):
        # Exercise the current candidate against the independent v1.6.32
        # immutable package's list, not a list derived from this candidate.
        signed_previous = (ROOT / 'tests/fixtures/review-ui-v1.6.32.json').read_bytes()
        self.assertEqual('ece33ce466066c2de533a55393d26a107921561895fbcca3b168af49b330c912', ui.sha(signed_previous))
        previous_rows = json.loads(signed_previous)['files']
        project, digest = self._predecessor_project(rows=previous_rows, version='1.6.32')
        report = pf._new_report()
        pf.check_ui_lineage(report, ROOT, project, digest, required=True)
        self.assertTrue(report['ok'], report['issues'])
        lineage = report['checks']['ui_lineage']
        self.assertTrue(lineage['verified'])
        self.assertEqual(('20->20', 20, 20, []), (
            lineage['mode'], lineage['count'], lineage['verified_count'], lineage['additions']))
        self.assertEqual('1.6.32', lineage['version'])
        self.assertEqual(digest, lineage['bound_predecessor_sha256'])

        shipped = json.loads((ui.ASSETS / 'manifest.json').read_bytes())['files']
        self.assertEqual(20, len(shipped))
        self.assertEqual(set(ui.TARGETS), {row['asset'] for row in shipped})
        for row in shipped:
            path = ui.resolve_asset_path(ui.ASSETS, row['asset'])
            self.assertEqual(ui.sha(path.read_bytes()), row['after_sha256'], row['asset'])

    # -- 接受形状：20 -> 20 稳态、17 -> 17 历史、27 -> 30 历史边 ---------------
    def test_accepted_shapes_and_history_edges(self):
        # 20 -> 20 稳态：前驱已是 20 项，before 全等于前驱 after，三项新增不再有过渡策略。
        steady_previous = self._copy_rows(self.new)
        steady_proposed = self._copy_rows(self.new)
        for row in steady_proposed:
            row['before_sha256'] = self._row(steady_previous, row['asset'])['after_sha256']
        steady = self._edges(previous=steady_previous, proposed=steady_proposed)
        self.assertEqual('20->20', steady['mode'])
        self.assertEqual((20, 20), (steady['from'], steady['to']))
        self.assertEqual(20, steady['carried'])
        self.assertEqual(20, steady['verified_count'])
        self.assertEqual([], steady['additions'])

        # 17 -> 17：只删新增行的候选恰好是冻结 17 项历史清单，按老语义放行。
        legacy_only = [row for row in self.new if row['asset'] not in ui.TRANSITION_ADDED_TARGETS]
        self.assertEqual(17, len(legacy_only))
        historical = self._edges(proposed=legacy_only)
        self.assertEqual('17->17', historical['mode'])
        self.assertEqual(17, historical['verified_count'])
        self.assertEqual([], historical['additions'])

        # 逐边保留历史（都是 17 项同集，只能走历史辅助校验 pf.verify_ui_edges）。
        v1629 = json.loads((ROOT / self.FIXTURE.format('1.6.29')).read_text(encoding='utf-8'))['files']
        v1628 = json.loads((ROOT / self.FIXTURE.format('1.6.28')).read_text(encoding='utf-8'))['files']
        v1627 = json.loads((ROOT / self.FIXTURE.format('1.6.27')).read_text(encoding='utf-8'))['files']
        # v1.6.27 -> v1.6.28：变化面 {server.py, workflow_query.py}（原片段既有断言）。
        pf.verify_ui_edges(v1627, v1628)
        self.assertEqual({'server.py', 'workflow_query.py'},
                         {row['asset'] for row in v1628
                          if row['before_sha256'] != row['after_sha256']})
        # v1.6.28 -> v1.6.29：变化面 {monitor_overview.py, xiaoba-monitor.html}（原片段既有断言）。
        pf.verify_ui_edges(v1628, v1629)
        self.assertEqual({'monitor_overview.py', 'xiaoba-monitor.html'},
                         {row['asset'] for row in v1629
                          if row['before_sha256'] != row['after_sha256']})
        # v1.6.29 -> v1.6.30：候选清单相对 v1.6.29 恰换这 4 项（原片段既有断言，逐字沿用）。
        pf.verify_ui_edges(v1629, self.old)
        self.assertEqual({'monitor_overview.py', 'monitor-review-center.js',
                          'xiaoba-monitor.html', 'server.py'},
                         {row['asset'] for row in self.old
                          if row['before_sha256'] != row['after_sha256']})
        # 历史辅助校验不能替代正式预检：20 项候选必须被显式拒绝
        # （令牌：legacy 17->17 / cannot validate the 20-item candidate）。
        with self.assertRaisesRegex(ValueError, 'legacy 17->17') as refused:
            pf.verify_ui_edges(self.old, self.new)
        self.assertIn('cannot validate the 20-item candidate', str(refused.exception))

    # -- 逐行负例：20 行 × 2 处独立篡改 + 删除/重复/第三值/前驱重定向 ------------
    def test_row_level_negatives(self):
        # 逐行负例：每行两处独立篡改，都走正式校验器并按具体原因断言（不写整句）。
        for item in self.new:
            asset = item['asset']
            with self.subTest(edge='before_sha256', asset=asset):
                if item['before_sha256'] is None:
                    # 前驱里根本不存在该资产：null 才是合法值，换成任意合法摘要即越界。
                    wrong = self._candidate(asset, before_sha256='a' * 64)
                    reason = 'before_sha256 null'
                elif asset in ui.TRANSITION_ADDED_TARGETS:
                    # backends：before 必须绑定前驱 SOURCE_MANIFEST 摘要，不能缺省。
                    wrong = self._candidate(asset, before_sha256=None)
                    reason = 'must declare the predecessor SOURCE_MANIFEST digest'
                else:
                    wrong = self._candidate(asset, before_sha256=None)
                    reason = 'digest chain broken for'
                with self.assertRaisesRegex(ValueError, reason) as caught:
                    self._edges(proposed=wrong)
                self.assertIn(asset, str(caught.exception))
            with self.subTest(edge='relative', asset=asset):
                with self.assertRaisesRegex(ValueError, 'path redirected in candidate row') as caught:
                    self._edges(proposed=self._candidate(asset, relative='wrong'))
                self.assertIn(asset, str(caught.exception))

        # 少一行：20 项少一个续存项，先撞“受管集只增不减”。
        with self.subTest(edge='drop-last-row'):
            with self.assertRaisesRegex(ValueError, 'unexpected proposed asset set|removed asset'):
                self._edges(proposed=self.new[:-1])

        # 续存项的 before 改成第三个合法值（既不是前驱摘要，也不是候选摘要）。
        with self.subTest(case='carried row before set to a third value'):
            wrong = self._candidate('monitor_taskcards.py', before_sha256='d' * 64)
            with self.assertRaisesRegex(ValueError, 'digest chain broken for') as caught:
                self._edges(proposed=wrong)
            self.assertIn('monitor_taskcards.py', str(caught.exception))

        # 重复行：先于任何摘要比较被拒。
        with self.subTest(case='duplicate row'):
            duplicated = self._copy_rows(self.new)
            duplicated.append(dict(duplicated[0]))
            with self.assertRaisesRegex(ValueError, 'duplicate asset row'):
                self._edges(proposed=duplicated)

        # 前驱某行被改到别处：即使资产名对、摘要链对，也必须拒。
        with self.subTest(case='predecessor row path redirected'):
            previous = self._copy_rows(self.old)
            self._row(previous, 'monitor_web.py')['relative'] = \
                '工具/小八监看/monitor_core/modules/moved.py'
            with self.assertRaisesRegex(ValueError, 'path redirected in predecessor row') as caught:
                self._edges(previous=previous)
            self.assertIn('monitor_web.py', str(caught.exception))

        # 负例互不污染：全部走各自副本后，同一条完整链仍然成立。
        edges = self._edges()
        self.assertEqual(('17->20', 20), (edges['mode'], edges['verified_count']))

    # -- 合并口径负例：半合并形状 / 未知第四项 / 新增项绑定 --------------------
    def test_half_merges_unknown_assets_and_binding_negatives(self):
        # 17 -> 19（缺 sfx）：3A 的半个合并，不是合并口径。
        without_sfx = [row for row in self.new if row['asset'] != 'monitor_sfx.py']
        with self.subTest(case='17 -> 19 half merge'):
            with self.assertRaisesRegex(ValueError, 'unexpected proposed asset set') as caught:
                self._edges(proposed=without_sfx)
            self.assertIn('got 19 assets', str(caught.exception))
            self.assertIn('expected exactly 20', str(caught.exception))
        # 17 -> 18（sfx_first 形状）：只加 sfx，同样必须拒。
        sfx_only = [row for row in self.new
                    if row['asset'] not in ('monitor_portal.py', 'monitor_backends.py')]
        self.assertEqual(18, len(sfx_only))
        with self.subTest(case='17 -> 18 sfx-only shape'):
            with self.assertRaisesRegex(ValueError, 'unexpected proposed asset set') as caught:
                self._edges(proposed=sfx_only)
            self.assertIn('got 18 assets', str(caught.exception))
        # 19 -> 20 / 18 -> 20：半个合并的前驱再加满，也不是接受形状。
        for count, previous in ((19, without_sfx), (18, sfx_only)):
            with self.subTest(case='%d -> 20 previous shape' % count):
                with self.assertRaisesRegex(ValueError, 'unexpected previous asset set') as caught:
                    self._edges(previous=previous)
                self.assertIn('got %d assets' % count, str(caught.exception))
        # 删除任一续存项：受管集只增不减。
        with self.subTest(case='removed carried asset'):
            with self.assertRaisesRegex(ValueError, 'removed asset') as caught:
                self._edges(proposed=[row for row in self.new if row['asset'] != 'monitor_web.py'])
            self.assertIn('monitor_web.py', str(caught.exception))
            self.assertIn('the managed install set never shrinks', str(caught.exception))

        # 第 21 个未知资产：结构校验与过渡校验各用各的令牌。
        with self.subTest(case='a 21st unknown asset'):
            ghost = {'asset': 'monitor_ghost.py', 'base': 'assistant',
                     'relative': '工具/小八监看/monitor_core/modules/ghost.py',
                     'before_sha256': None, 'after_sha256': 'c' * 64}
            extra = self._copy_rows(self.new) + [ghost]
            with self.assertRaisesRegex(ValueError, 'unknown added asset') as caught:
                self._edges(proposed=extra)
            self.assertIn('monitor_ghost.py', str(caught.exception))
            self.assertIn('only monitor_backends.py, monitor_portal.py, monitor_sfx.py may join',
                          str(caught.exception))
            with self.assertRaisesRegex(ValueError, 'unsupported target asset'):
                ui.validate_transition_manifest(extra)

        # (a) portal / sfx 前驱从未发货：before_sha256 必须显式 null（结构 + 策略两处）。
        for asset in ('monitor_portal.py', 'monitor_sfx.py'):
            with self.subTest(case='must_be_null asset forged', asset=asset):
                wrong = self._candidate(asset, before_sha256='a' * 64)
                with self.assertRaisesRegex(ValueError, 'before_sha256 null') as caught:
                    self._edges(proposed=wrong)
                self.assertIn(asset, str(caught.exception))
                with self.assertRaisesRegex(ValueError, 'before_sha256 null'):
                    ui.check_transition_before_policy(wrong)
        # (b) before = 空串 / 63 位：格式不合法，先于任何策略判定。
        for asset in ('monitor_backends.py', 'monitor_sfx.py'):
            for value in ('', '0' * 63):
                with self.subTest(case='malformed before', asset=asset, value=value):
                    with self.assertRaisesRegex(ValueError, 'malformed before_sha256') as caught:
                        self._edges(proposed=self._candidate(asset, before_sha256=value))
                    self.assertIn(asset, str(caught.exception))
        # (c) backends 的 before 不能拿候选自己“自证”。并跑前内容不变 → 候选自身摘要恰好等于真实前驱
        # 绑定值，所以“拿 after 当 before”在本阶段与合法值同值，不再是可用的伪造值；按并跑前口径改为
        # 合成变异：把这一行两端一起换成一个**非前驱**摘要（before = after = 伪造值），候选仍不得凭
        # 自己改写后的 after 反过来定义 before；并保留“核实未变前驱”的正例对照，绑定不弱化。
        with self.subTest(case='backends before must not self-certify'):
            bound = self.predecessor_files[self.BACKENDS_SOURCE_REL]
            own = ui.sha(ui.resolve_asset_path(ui.ASSETS, 'monitor_backends.py').read_bytes())
            stage_row = self._row(self.new, 'monitor_backends.py')
            # 先钉住本阶段事实：真实前驱包内字节 == 候选资产字节（内容不变），自证值与绑定值同值。
            self.assertEqual(bound, own)
            self.assertEqual(stage_row['after_sha256'], own)
            self.assertEqual(bound, stage_row['before_sha256'])
            forged = ui.sha(b'# self-certified candidate bytes\n')
            self.assertNotEqual(bound, forged)
            self.assertNotEqual(stage_row['after_sha256'], forged)
            # 伪造一：只把 before 换成非前驱摘要（after 不动）→ 必须拒。
            with self.assertRaisesRegex(ValueError, 'not bound to predecessor') as only_before:
                self._edges(proposed=self._candidate('monitor_backends.py', before_sha256=forged))
            self.assertIn('monitor_backends.py', str(only_before.exception))
            self.assertIn('SOURCE_MANIFEST', str(only_before.exception))
            # 伪造二：before = after = 同一非前驱摘要（候选同时改写本行两端）→ 仍必须拒，不得自证。
            with self.assertRaisesRegex(ValueError, 'not bound to predecessor') as both_ends:
                self._edges(proposed=self._candidate('monitor_backends.py',
                                                    before_sha256=forged, after_sha256=forged))
            self.assertIn('monitor_backends.py', str(both_ends.exception))
            self.assertIn('SOURCE_MANIFEST', str(both_ends.exception))
            # 正例对照：未变的前驱（真实包内字节）+ 未变的内容，同一条 17 -> 20 完整链仍成立。
            verified = self._edges()
            self.assertEqual('17->20', verified['mode'])
            self.assertEqual(20, verified['verified_count'])
            self.assertIn('monitor_backends.py', verified['additions'])
        # (d) 前驱包内 backends 字节被篡改：与 SOURCE_MANIFEST 声明不符（新目录，不复原）。
        with self.subTest(case='predecessor backends bytes tampered'):
            tampered_base, tampered_files = self._predecessor_package()
            self._write(tampered_base / self.BACKENDS_SOURCE_REL,
                        self.backends_fixture + b'# tampered\n')
            with self.assertRaisesRegex(ValueError, 'predecessor file not bound to its manifest'):
                self._edges(predecessor_files=tampered_files, predecessor_base=tampered_base)
        # (e) 前驱 SOURCE_MANIFEST 少了 backends 键：新增项无从绑定。
        with self.subTest(case='predecessor manifest lost the backends key'):
            stripped = self._predecessor_package()[1]
            stripped.pop(self.BACKENDS_SOURCE_REL)
            with self.assertRaisesRegex(ValueError, 'predecessor file missing from SOURCE_MANIFEST'):
                self._edges(predecessor_files=stripped)

    # -- 前驱缺失证据：portal / sfx 三处必须缺失（清单键与包内文件各自过一遍） -----
    def test_predecessor_absence_evidence(self):
        # 清单里已经登记了投影键或原安装位置键 → already lists（每个键单独造，才不虚覆盖）。
        for asset, key in (('monitor_portal.py', self.PORTAL_ASSET_REL),
                           ('monitor_portal.py', self.PORTAL_SOURCE_REL),
                           ('monitor_sfx.py', self.SFX_ASSET_REL),
                           ('monitor_sfx.py', self.SFX_SOURCE_REL)):
            with self.subTest(case='predecessor manifest already lists', asset=asset, key=key):
                base, files = self._predecessor_package(extra_keys=(key,))
                with self.assertRaisesRegex(ValueError, 'already lists') as caught:
                    self._edges(predecessor_files=files, predecessor_base=base)
                self.assertIn(key, str(caught.exception))
        # 包里真的落着这两个文件（清单没登记也算“已存在”）→ already ships。
        for asset, key in (('monitor_portal.py', self.PORTAL_ASSET_REL),
                           ('monitor_portal.py', self.PORTAL_SOURCE_REL),
                           ('monitor_sfx.py', self.SFX_ASSET_REL),
                           ('monitor_sfx.py', self.SFX_SOURCE_REL)):
            with self.subTest(case='predecessor package already ships', asset=asset, key=key):
                base, files = self._predecessor_package(extra_files=(key,))
                with self.assertRaisesRegex(ValueError, 'already ships') as caught:
                    self._edges(predecessor_files=files, predecessor_base=base)
                self.assertIn(key, str(caught.exception))
        # backends 是 bound_predecessor_source：不许同时是前驱的 UI 资产（键/文件两条）。
        with self.subTest(case='backends registered as a predecessor UI asset'):
            base, files = self._predecessor_package(extra_keys=(self.BACKENDS_ASSET_REL,))
            with self.assertRaisesRegex(ValueError, 'must not be a predecessor UI asset') as caught:
                self._edges(predecessor_files=files, predecessor_base=base)
            self.assertIn(self.BACKENDS_ASSET_REL, str(caught.exception))
        with self.subTest(case='backends file already in the predecessor package'):
            base, files = self._predecessor_package(extra_files=(self.BACKENDS_ASSET_REL,))
            with self.assertRaisesRegex(ValueError, 'must not exist in the predecessor package') as caught:
                self._edges(predecessor_files=files, predecessor_base=base)
            self.assertIn(self.BACKENDS_ASSET_REL, str(caught.exception))
        # 正例对照：与本变体无关的源条目（另一条 monitor 源）不参与判定，17 -> 20 仍成立。
        with self.subTest(case='unrelated predecessor source does not block'):
            base, files = self._predecessor_package(
                extra_keys=('src/xiaoba_monitor_shared/monitor_core/modules/overview.py',))
            edges = self._edges(predecessor_files=files, predecessor_base=base)
            self.assertEqual('17->20', edges['mode'])
            self.assertEqual(20, edges['verified_count'])

    # -- 缺前驱：20 项候选强制停住，17 项候选保留老语义 -------------------------
    def test_partial_ui_check_warns_and_strict_check_stops(self):
        # 候选已是 20 项（合并过渡）：缺前驱一律停住，不再只是 warning；回执保留历史 token。
        for project, digest in [(None, None), (ROOT, None), (None, 'a' * 64)]:
            for required in (False, True):
                with self.subTest(project=project, digest=digest, required=required):
                    report = pf._new_report()
                    pf.check_ui_lineage(report, ROOT, project, digest, required=required)
                    entry = report['checks']['ui_lineage']
                    self.assertFalse(entry['verified'])
                    self.assertEqual('partial', entry['scope'])
                    self.assertEqual('no_bound_predecessor', entry['reason'])
                    self.assertIn('不能据此派审', entry['warning'])
                    self.assertIn('20 项（17 -> 20 过渡）', entry['warning'])
                    self.assertFalse(report['ok'])
                    self.assertEqual('ui_predecessor_required', report['issues'][0]['code'])
                    self.assertIn('不能据此派审', report['issues'][0]['message'])

        # 老语义保留：冻结的 17 项候选 + 不强制，只算离线局部检查（warning，不报 issue）。
        mini = self._scratch()
        self._write(mini / self.UI_MANIFEST_RELATIVE, json.dumps({'version': 1, 'files': self.old}))
        report = pf._new_report()
        pf.check_ui_lineage(report, mini, None, None, required=False)
        entry = report['checks']['ui_lineage']
        self.assertFalse(entry['verified'])
        self.assertEqual('partial', entry['scope'])
        self.assertIn('不能据此派审', entry['warning'])
        self.assertTrue(report['ok'])
        self.assertEqual([], report['issues'])
        # 但 required=True 时，17 项候选也必须停住（离线条目不能自称已核对前驱）。
        strict = pf._new_report()
        pf.check_ui_lineage(strict, mini, None, None, required=True)
        self.assertFalse(strict['ok'])
        self.assertEqual('ui_predecessor_required', strict['issues'][0]['code'])

    # -- 前驱包加载：真实 index / SOURCE_MANIFEST 绑定 --------------------------
    def test_preflight_checks_actual_predecessor(self):
        transition = self._scratch()
        self._write(transition / self.UI_MANIFEST_RELATIVE, json.dumps({'version': 1, 'files': self.new}))
        project, digest = self._predecessor_project()
        report = pf._new_report()
        pf.check_ui_lineage(report, transition, project, digest)
        entry = report['checks']['ui_lineage']
        self.assertTrue(entry['verified'])
        self.assertEqual('pre_switch', entry['scope'])
        self.assertEqual('17->20', entry['mode'])
        self.assertEqual(20, entry['verified_count'])
        self.assertEqual(17, entry['count'])
        self.assertEqual(list(self.ADDITIONS), entry['additions'])
        self.assertEqual(digest, entry['bound_predecessor_sha256'])
        self.assertEqual('1.6.30', entry['version'])
        self.assertTrue(report['ok'])
        self.assertEqual([], report['issues'])

        # 切换 index 指向另一个 release 后，旧前驱不得再被认证为活动前驱。
        later_rows = self._copy_rows(self.old)
        self._row(later_rows, 'monitor_web.py')['after_sha256'] = 'e' * 64
        self._predecessor_project(project, rows=later_rows, release_path='next',
                                  version='1.6.31-rc', write_index=False)
        self._write(project / '.runtime' / 'releases' / 'index.json', json.dumps({
            'current_release': '1.6.31-rc',
            'releases': [{'path': 'sample', 'version': '1.6.30'},
                         {'path': 'next', 'version': '1.6.31-rc'}]}))
        switched = pf._new_report()
        pf.check_ui_lineage(switched, transition, project, digest, required=True)
        self.assertFalse(switched['ok'])
        self.assertFalse(switched['checks']['ui_lineage']['verified'])
        self.assertEqual('ui_predecessor_mismatch', switched['issues'][0]['code'])
        self.assertIn('predecessor changed', switched['checks']['ui_lineage']['error'])

        # 前驱 UI 清单内容被改：哈希与 SOURCE_MANIFEST 的绑定值不符，必须 False。
        drift_project, drift_digest = self._predecessor_project()
        drifted_rows = self._copy_rows(self.old)
        self._row(drifted_rows, 'server.py')['after_sha256'] = 'f' * 64
        self._write(drift_project / '.runtime' / 'releases' / 'sample' / 'agentos'
                    / self.UI_MANIFEST_RELATIVE,
                    json.dumps({'version': 1, 'files': drifted_rows}))
        drift = pf._new_report()
        pf.check_ui_lineage(drift, transition, drift_project, drift_digest)
        self.assertFalse(drift['ok'])
        self.assertFalse(drift['checks']['ui_lineage']['verified'])
        self.assertIn('not bound to its SOURCE_MANIFEST', drift['checks']['ui_lineage']['error'])

        # 前驱包级别的失败：版本缺失 / SOURCE_MANIFEST 没绑定 UI 清单 / release path 越界。
        for case, options, token in [
                ('version-unsupported', {'ui_version': None},
                 'predecessor UI manifest version unsupported'),
                ('no-ui-manifest-binding', {'bind_ui_manifest': False},
                 'predecessor UI manifest has no SOURCE_MANIFEST binding'),
                ('release-path-escape', {'release_path': '../evil'},
                 'release path must be one relative segment')]:
            with self.subTest(case=case):
                broken, broken_digest = self._predecessor_project(**options)
                report = pf._new_report()
                pf.check_ui_lineage(report, transition, broken, broken_digest, required=True)
                self.assertFalse(report['checks']['ui_lineage']['verified'])
                self.assertFalse(report['ok'])
                self.assertEqual('ui_predecessor_mismatch', report['issues'][0]['code'])
                self.assertIn(token, report['checks']['ui_lineage']['error'])

        # 候选清单结构不合法（19 条 = 半合并）：结构校验报 ui_manifest_structure，不能算通过。
        # 显式删 monitor_sfx.py 那一行，漏项 token 与清单行序无关。
        short = self._scratch()
        self._write(short / self.UI_MANIFEST_RELATIVE, json.dumps(
            {'version': 1, 'files': [row for row in self.new if row['asset'] != 'monitor_sfx.py']}))
        report = pf._new_report()
        pf.check_ui_manifest(report, short, project=None, assistant=None)
        self.assertFalse(report['ok'])
        self.assertEqual('ui_manifest_structure', report['issues'][0]['code'])
        self.assertIn('期望 20 条，实际 19 条', report['issues'][0]['message'])
        self.assertIn('漏项 [monitor_sfx.py]', report['issues'][0]['message'])

        # 打包投影登记漏掉合并三项：check_projection_registry_agreement 必须报 mismatch，
        # 且回执里的 17 源 / 17 投影 / 20 目标 / managed_transition 数字口径正确。
        drift_tree = self._scratch()
        pairs = ''.join('    ({!r}, {!r}),\n'.format(
            source, 'src/xiaoba_agentos/review_ui_assets/' + asset)
            for asset, source in ui.MONITOR_ASSET_SOURCES.items()
            if asset not in ui.TRANSITION_ADDED_TARGETS)
        self._write(drift_tree / 'scripts' / 'create_manifest.py',
                    '_MONITOR_UI_PROJECTIONS = (\n' + pairs + ')\n')
        report = pf._new_report()
        pf.check_projection_registry_agreement(report, drift_tree)
        self.assertFalse(report['ok'])
        self.assertEqual('ui_projection_registry_mismatch', report['issues'][0]['code'])
        registry = report['checks']['projection_registry']
        self.assertEqual(14, registry['projections'])
        self.assertEqual(17, registry['monitor_sources'])
        self.assertEqual(20, registry['targets'])
        self.assertEqual([17, 20], registry['managed_transition'])
        self.assertEqual(3, len(registry['missing']))
