"""发布声明必须绑定已上线的那一版，且已执行步骤逐字节不变。

切换预检 `switch_release.checked_spec` 对 `docs/DEPLOYMENT.json` 有两条硬要求：
新包声明的 `from_source_manifest_sha256` 必须等于活动发布 `RELEASE.json` 的
`agentos_source_manifest_sha256`；每个已执行步骤的哈希必须等于
`.runtime/release-steps.json` 里记录的哈希。

历史 v1.6.30 → v1.6.31 走冻结声明；此版 v2.0.3 → v2.0.4 读活动候选声明。
两条线都以独立发布摘要为前驱，不从被测声明推导期望值。
步骤哈希 2026-11-02 抄自 `.runtime/release-steps.json`。RECORDED_STEPS 四步逐字节不变，篡改拒绝断言不变。
测试现场全部建在临时目录里，不读写线上。
"""
import json
import tempfile
import unittest
from pathlib import Path

from test_switch_release import Fixture, seal, switch, write

ROOT = Path(__file__).resolve().parents[1]
FROZEN_DEPLOYMENT = ROOT / 'tests/fixtures/deployment-v1.6.31.json'
FROZEN_DECLARATION_SHA256 = '2fcf88b909ad2cf3b98be1d9bf52c17b7f1dbb433a84b273d5dc4c48b5bdceb6'

HISTORICAL_V1630_SOURCE_MANIFEST_SHA256 = '4e94ff3fcfb01c2a055ab697fb05482fb8d8074d36a202d7e1281f5431ef02ce'
LIVE_V1631_SOURCE_MANIFEST_SHA256 = '9a770a81a24624966c3758d0643a95d14fc7d9b0185544c9277fa0577a842911'
STALE_V1629_SOURCE_MANIFEST_SHA256 = '3a19794e3d5fd6d5a40a3f516fd661c830025554abeb07542f634d3e08ed97e7'
STALE_V1628_SOURCE_MANIFEST_SHA256 = 'f1f672effae97539a24c0a4ec4142f14789d60673c849eab76d915f324646c9c'
STALE_V1626_SOURCE_MANIFEST_SHA256 = '9fd7534c536f9dadea00bcc0ba1ad8e8c9c1e0d1ff2cc8a0d24298507af5cd96'
RECORDED_STEPS = {
    '0002-skills-root': ('v1.6.1', '71ca23fde7feb9d89db4345f264b728332901c38caaed9d6a4f7101b6b78ed48'),
    '0003-skills-index': ('v1.6.1', '05eecdb2dc836a7e1ab0e95343002b598d209bb5c6cc5cdf2ffa8a20498ded61'),
    '0004-knowledge-index': ('v1.6.1', 'c6113993c5987ae3e289c55502398ddfafc49ad667351a468ebd62e3f30dd972'),
    '0005-agy-configured-model': ('v1.6.5', 'ff4a98e0cb325cefe2b2cf01c3698d3d8564bed98e2747f534918f704cf098b1'),
}

FROZEN_LINEAGE = ('v1.6.30', HISTORICAL_V1630_SOURCE_MANIFEST_SHA256, 'v1.6.31')
LIVE_V1632_SOURCE_MANIFEST_SHA256 = '677a7b43df6f586a6421e04db76bbec5f195a49f656876fe378be8017c9baa3a'
LIVE_V1633_SOURCE_MANIFEST_SHA256 = '0aaed7fcae86e6709eabdbd1edda364dcad690371af05650738230b7793b1a05'
LIVE_V1634_SOURCE_MANIFEST_SHA256 = 'a40157155d491ea661d11bbe3bf2739da8aef01ab89e8433559d6cc0048da74e'
LIVE_V1635_SOURCE_MANIFEST_SHA256 = '3e5bcb83af1f4bb169446bb4484d39004cc1f6fcbcc6fa045288df1233244cb3'
LIVE_V1636_SOURCE_MANIFEST_SHA256 = '8bb05fe62805c3226d345904debaefea4f714f9044def3716a5affb75e32123c'
LIVE_V1637_SOURCE_MANIFEST_SHA256 = '0ed1d1bd85304c94348fa491771c7e23fe92aff78a78537f992117d69a1812f9'
LIVE_V1638_SOURCE_MANIFEST_SHA256 = '0adb6231ac869c336782c1f93bbd3983bdcd2e4916922c4cca26cb7c723847ac'
LIVE_V1639_SOURCE_MANIFEST_SHA256 = 'a2271f421960b6e1ead638afd9ea498b7cfd6b157a2b9366190d01c72dd3ad58'
LIVE_V1640_SOURCE_MANIFEST_SHA256 = '9acd68b3974f51ae8d7fd82d06c634af821b8d3e0f6af51112c686979041e4a1'
LIVE_V1641_SOURCE_MANIFEST_SHA256 = '6cfb4502adb3836e688ae375d4035325a79cdb78339ac9b1adac3e1f17ff1c85'
LIVE_V1642_SOURCE_MANIFEST_SHA256 = '5e1a43a7caf4beec93f5dfd0e8111215be4f842a4e48144bc55917c9155b75c6'
LIVE_V1643_SOURCE_MANIFEST_SHA256 = '3a1ee3b8c9de44f16bd93a1684eaafe529185666e8ab36d3f23350d835a4f1b3'
LIVE_V200_SOURCE_MANIFEST_SHA256 = 'd5fb36b1eee04b9728d9770fa64dd962e35cc691512f9a8bc9569b7e3b297418'
LIVE_V201_SOURCE_MANIFEST_SHA256 = '67e43372e349237a64291141633ee8b9027c348684b7099f8a42f41048ebe049'
LIVE_V202_SOURCE_MANIFEST_SHA256 = '79c11ca431c32a7a03999cfe17aa82fe1dba2c610764c354892199c648505d56'
LIVE_V203_SOURCE_MANIFEST_SHA256 = '16628aee890225a041219cbdb67b3cb2abcb4974bb9e5e154ffbb7d62219625e'
def candidate_lineage():
    import os
    import tomllib
    version = 'v' + tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']['version']
    if version == 'v1.6.42':
        return ('v1.6.41', LIVE_V1641_SOURCE_MANIFEST_SHA256, 'v1.6.42')
    if version == 'v1.6.43':
        return ('v1.6.42', LIVE_V1642_SOURCE_MANIFEST_SHA256, 'v1.6.43')
    if version == 'v2.0.0':
        return ('v1.6.43', LIVE_V1643_SOURCE_MANIFEST_SHA256, 'v2.0.0')
    if version == 'v2.0.1':
        return ('v2.0.0', LIVE_V200_SOURCE_MANIFEST_SHA256, 'v2.0.1')
    if version == 'v2.0.2':
        return ('v2.0.1', LIVE_V201_SOURCE_MANIFEST_SHA256, 'v2.0.2')
    if version == 'v2.0.3':
        return ('v2.0.2', LIVE_V202_SOURCE_MANIFEST_SHA256, 'v2.0.3')
    if version == 'v2.0.4':
        return ('v2.0.3', LIVE_V203_SOURCE_MANIFEST_SHA256, 'v2.0.4')
    from ui_predecessor import previous_listing
    predecessor, _ = previous_listing()
    previous = Path(os.environ['XIAOBA_TEST_PREDECESSOR']).resolve(strict=True)
    digest = switch.digest((previous / 'SOURCE_MANIFEST.json').read_bytes())
    records = json.loads((ROOT / 'docs/HISTORY_VERSIONS.json').read_bytes())['records']
    if [r['version'] for r in records[-2:]] != ['v' + predecessor, version]:
        raise ValueError('wrong predecessor release')
    return 'v' + predecessor, digest, version


CANDIDATE_LINEAGE = candidate_lineage()


class DeploymentPredecessorBindingTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.fx = Fixture(Path(temporary.name).resolve() / 'scene')
        self.layout = self.fx.layout

    def declaration(self):
        return json.loads((ROOT / 'docs/DEPLOYMENT.json').read_text(encoding='utf-8'))

    def frozen_declaration(self):
        payload = FROZEN_DEPLOYMENT.read_bytes()
        self.assertEqual(FROZEN_DECLARATION_SHA256, switch.digest(payload))
        return json.loads(payload)

    def write_candidate(self, declaration):
        write(self.layout.package / 'agentos' / switch.SPEC, switch.encoded(declaration))
        seal(self.layout.package)

    def scene(self, declaration, lineage):
        """合成已执行步骤；原包声明只取冻结夹具，不从待审声明倒推。"""
        self.write_candidate(declaration)
        runtime = self.layout.runtime
        index = switch.load(runtime / '.runtime/releases/index.json')
        by_id = {step['id']: step for step in self.frozen_declaration()['steps']}
        for version in sorted({recorded for recorded, _ in RECORDED_STEPS.values()}):
            original = runtime / '.runtime/releases' / version
            source = original / 'agentos'
            for name in switch.SOURCE_DIRS:
                (source / name).mkdir(parents=True, exist_ok=True)
            for name in switch.SOURCE_FILES:
                write(source / name, version + '\n')
            owned = [by_id[step_id] for step_id, (owner, _) in RECORDED_STEPS.items() if owner == version]
            write(source / switch.SPEC, switch.encoded({'schema_version': 1, 'steps': owned}))
            write(original / 'second-brain/root.md', version + '\n')
            write(original / 'interface/SKILL.md', version + '\n')
            for name in ('xiaoba', 'verify-release'):
                write(original / 'interface/scripts' / name,
                      '#!/usr/bin/env python3\nfrom pathlib import Path\nDEFAULT_CONFIG = Path("/unbound")\n')
            write(original / 'RELEASE.json', switch.encoded({'version': version, 'database_schema_version': 7}))
            seal(original)
            index['releases'].append({'version': version, 'path': version, 'status': 'verified_immutable',
                                      'files_manifest_sha256': switch.state(original / 'FILES.sha256')['sha256']})
        write(runtime / '.runtime/releases/index.json', switch.encoded(index))
        write(self.layout.history, switch.encoded({'steps': {step_id: {'release': owner, 'sha256': sha256}
                                                             for step_id, (owner, sha256) in RECORDED_STEPS.items()}}))
        assistant = self.layout.assistant
        write(assistant / 'skills/index.json', '{}\n')
        write(assistant / '系统/价值文件索引/index.json', '{}\n')
        config = switch.load(self.layout.config)
        config['skills'] = {'root_dir': str(assistant / 'skills'), 'index_path': str(assistant / 'skills/index.json')}
        config['knowledge'] = {'index_path': str(assistant / '系统/价值文件索引/index.json')}
        write(self.layout.config, switch.encoded(config))
        old_version, predecessor_sha256, new_version = lineage
        return ({'version': old_version, 'database_schema_version': 7,
                 'agentos_source_manifest_sha256': predecessor_sha256},
                {'version': new_version, 'database_schema_version': 7})

    def assert_binds_lineage(self, declaration, lineage):
        self.assertEqual(lineage[1], declaration['from_source_manifest_sha256'])
        self.assertEqual(sorted(RECORDED_STEPS), sorted(step['id'] for step in declaration['steps']))
        for step in declaration['steps']:
            self.assertEqual(RECORDED_STEPS[step['id']][1], switch.digest(switch.encoded(step)),
                             f"{step['id']} 与线上已执行记录不同，预检会报 executed step has been modified")
        old, new = self.scene(declaration, lineage)
        spec = switch.checked_spec(self.layout, old, new)
        self.assertEqual(lineage[1], spec['from_source_manifest_sha256'])

    def test_frozen_v1631_declaration_keeps_its_original_predecessor(self):
        self.assert_binds_lineage(self.frozen_declaration(), FROZEN_LINEAGE)

    def test_repository_declaration_binds_the_live_release_and_keeps_executed_steps(self):
        self.assert_binds_lineage(self.declaration(), CANDIDATE_LINEAGE)

    def test_candidate_cannot_reuse_older_declaration_or_skip_any_predecessor(self):
        old, new = self.scene(self.declaration(), CANDIDATE_LINEAGE)
        for stale in (LIVE_V202_SOURCE_MANIFEST_SHA256, LIVE_V201_SOURCE_MANIFEST_SHA256, LIVE_V200_SOURCE_MANIFEST_SHA256, LIVE_V1643_SOURCE_MANIFEST_SHA256, LIVE_V1642_SOURCE_MANIFEST_SHA256, LIVE_V1641_SOURCE_MANIFEST_SHA256, LIVE_V1640_SOURCE_MANIFEST_SHA256, LIVE_V1639_SOURCE_MANIFEST_SHA256, LIVE_V1638_SOURCE_MANIFEST_SHA256, LIVE_V1637_SOURCE_MANIFEST_SHA256, LIVE_V1636_SOURCE_MANIFEST_SHA256, LIVE_V1635_SOURCE_MANIFEST_SHA256, LIVE_V1634_SOURCE_MANIFEST_SHA256, LIVE_V1633_SOURCE_MANIFEST_SHA256, LIVE_V1632_SOURCE_MANIFEST_SHA256, LIVE_V1631_SOURCE_MANIFEST_SHA256, HISTORICAL_V1630_SOURCE_MANIFEST_SHA256, STALE_V1629_SOURCE_MANIFEST_SHA256,
                      STALE_V1628_SOURCE_MANIFEST_SHA256, STALE_V1626_SOURCE_MANIFEST_SHA256):
            with self.subTest(stale=stale):
                declaration = self.frozen_declaration()
                declaration['from_source_manifest_sha256'] = stale
                self.write_candidate(declaration)
                with self.assertRaisesRegex(switch.SwitchError, 'deployment predecessor binding mismatch'):
                    switch.checked_spec(self.layout, old, new)

    def test_declaration_still_bound_to_the_previous_release_is_rejected(self):
        declaration = self.frozen_declaration()
        declaration['from_source_manifest_sha256'] = STALE_V1626_SOURCE_MANIFEST_SHA256
        old, new = self.scene(declaration, FROZEN_LINEAGE)
        with self.assertRaisesRegex(switch.SwitchError, 'deployment predecessor binding mismatch'):
            switch.checked_spec(self.layout, old, new)

    def test_inherited_v1629_binding_cannot_skip_the_active_v1630_release(self):
        declaration = self.frozen_declaration()
        declaration['from_source_manifest_sha256'] = STALE_V1629_SOURCE_MANIFEST_SHA256
        old, new = self.scene(declaration, FROZEN_LINEAGE)
        with self.assertRaisesRegex(switch.SwitchError, 'deployment predecessor binding mismatch'):
            switch.checked_spec(self.layout, old, new)

    def test_inherited_v1628_binding_cannot_skip_the_active_v1630_release(self):
        declaration = self.frozen_declaration()
        declaration['from_source_manifest_sha256'] = STALE_V1628_SOURCE_MANIFEST_SHA256
        old, new = self.scene(declaration, FROZEN_LINEAGE)
        with self.assertRaisesRegex(switch.SwitchError, 'deployment predecessor binding mismatch'):
            switch.checked_spec(self.layout, old, new)

    def test_editing_an_executed_step_is_rejected_even_with_the_right_predecessor(self):
        declaration = self.declaration()
        target = next(step for step in declaration['steps'] if step['id'] == '0004-knowledge-index')
        # 只改一个仍然合法的前置值：结构门禁都过得去，能拦住它的只剩历史步骤哈希核对。
        target['check'] = dict(target['check'], value='knowledge/renamed.json')
        old, new = self.scene(declaration, CANDIDATE_LINEAGE)
        with self.assertRaisesRegex(switch.SwitchError, 'executed step has been modified'):
            switch.checked_spec(self.layout, old, new)

    def test_this_release_adds_no_step(self):
        self.assertEqual(sorted(RECORDED_STEPS), sorted(step['id'] for step in self.declaration()['steps']),
                         'v2.0.4 不新增编号步骤：声明里的步骤必须正好是线上已执行的那四个')


if __name__ == '__main__':
    unittest.main()
