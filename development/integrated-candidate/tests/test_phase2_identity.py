"""Same executable aliases must not become independent review seats.

Rows 1-4 are the frozen 2C assertions (docs/truth-tables/phase2-entry-identity.md);
the added classes only cover negative, family-alias and non-regression cases for
the same identity comparison, plus the host-vote entry identity rows. Nothing here
changes launch parameters, the real readiness gate or the ticket threshold, and no
seat or ticket is created by these tests.
"""
import json
import tempfile
import unittest
from pathlib import Path

from xiaoba_agentos import pool_dispatch as pd, review_binding as rb


class ReviewIdentity(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.real = Path(td.name).resolve() / 'tool-real'
        self.real.write_bytes(b'fixture')
        self.alias = self.real.with_name('tool')
        self.alias.symlink_to(self.real)
        self.pool = dict(interface='cli', entry=str(self.alias), entry_program=str(self.alias),
                         agent_type='other', model='A  Model')
        self.host = dict(interface='cli', entry=str(self.real), model='a model')

    def test_same_source_denied(self):
        key = pd.independence_pair(self.pool)
        host = dict(id='host', independence=pd.independence_pair(self.host))
        self.assertEqual(key, host['independence'])
        self.assertEqual(self.pool['entry_program'], str(self.alias))
        seat = dict(node_id='P', ready_review=True, independence=key, enabled=True,
                    test_passed=True, role='review')
        with self.assertRaises(ValueError):
            rb.check_pair([seat], ['P'], [], host)
        sibling = dict(seat, node_id='Q', independence=host['independence'])
        with self.assertRaises(ValueError):
            rb.check_pair([seat, sibling], ['P', 'Q'], [])
        self.assertEqual(rb.expand_exclusions([seat, sibling], ['P'], None), ['P', 'Q'])

    def test_different_model(self):
        self.assertNotEqual(pd.independence_pair(self.pool),
                            pd.independence_pair(dict(self.host, model='other-model')))

    def test_family_tokens_preserved(self):
        for kind in ('workbuddy', 'codebuddy'):
            data = dict(self.pool, agent_type=kind, entry_program='cli:codebuddy')
            self.assertEqual(pd.independence_pair(data), ('cli:codebuddy', 'a model'))
        a = dict(self.pool, agent_type='dsh', entry_program='cli:dsh')
        b = dict(self.host, agent_type='dsh', model='other-model')
        self.assertEqual(pd.independence_pair(a), pd.independence_pair(b))

    def test_loop_not_independent(self):
        path = self.real.with_name('loop')
        path.symlink_to(path)
        with self.assertRaises(ValueError):
            pd.independence_pair(dict(self.pool, entry_program=str(path)))


class IdentityNegatives(unittest.TestCase):
    """Added negative cases: cached rows, virtual fixtures, unverifiable links."""

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.real = self.root / 'tool-real'
        self.real.write_bytes(b'fixture')
        self.alias = self.root / 'tool'
        self.alias.symlink_to(self.real)

    def _node(self, **over):
        node = dict(interface='cli', entry=str(self.alias), entry_program=str(self.alias),
                    agent_type='other', model='m1')
        node.update(over)
        return node

    def test_cached_absolute_row_matches_bare_host_entry(self):
        """Pool row (cached alias) and host row (real path) are one source."""
        pool_node = self._node()
        host_node = dict(interface='cli', entry=str(self.real), agent_type='other', model='m1')
        self.assertEqual(pd.entry_program(pool_node), str(self.real))
        self.assertEqual(pd.entry_program(pool_node), pd.entry_program(host_node))
        self.assertEqual(pd.independence_pair(pool_node), pd.independence_pair(host_node))
        # Uncached sibling alias of the same program collapses the same way.
        other_alias = self.root / 'tool-second'
        other_alias.symlink_to(self.alias)
        self.assertEqual(pd.independence_pair(self._node(entry_program=str(other_alias))),
                         pd.independence_pair(host_node))

    def test_relative_family_tokens_are_returned_verbatim(self):
        for token in ('cli:codex', 'cli:codebuddy', 'cli:dsh', 'TEST shared entry', 'dsh'):
            node = self._node(entry=token, entry_program=token)
            self.assertEqual(pd.entry_program(node), token)
            self.assertEqual(pd.independence_pair(node)[0], token)

    def test_absent_absolute_entry_keeps_virtual_path_semantics(self):
        missing = str(self.root / 'not-installed' / 'tool')
        cached = pd.entry_program(self._node(entry=missing, entry_program=missing))
        bare = pd.entry_program(dict(interface='cli', entry=missing, agent_type='other'))
        self.assertEqual(cached, bare)
        self.assertEqual(cached, str(Path(missing).resolve(strict=False)))
        self.assertFalse(pd._entry_present(missing))

    def test_dangling_alias_does_not_adopt_target_identity(self):
        gone = self.root / 'gone'
        link = self.root / 'alias-to-gone'
        link.symlink_to(gone)
        link_id = pd.entry_program(self._node(entry=str(link), entry_program=str(link)))
        target_id = pd.entry_program(self._node(entry=str(gone), entry_program=str(gone)))
        self.assertNotEqual(link_id, target_id)
        self.assertNotEqual(link_id, str(self.real))
        self.assertFalse(pd._entry_present(link))
        self.assertFalse(pd._entry_present(gone))

    def test_unverifiable_link_refused_for_both_roles(self):
        loop = self.root / 'loop'
        loop.symlink_to(loop)
        for label, node in (
            ('pool', self._node(entry=str(loop), entry_program=str(loop))),
            ('host', dict(id='H', **self._node(entry=str(loop), entry_program=str(loop)))),
        ):
            with self.subTest(role=label):
                with self.assertRaises(ValueError):
                    pd.independence_pair(node)

    def test_independent_models_are_not_over_rejected(self):
        seat = dict(node_id='P', ready_review=True, enabled=True, test_passed=True,
                    role='review', independence=pd.independence_pair(self._node()))
        host = dict(id='host', independence=pd.independence_pair(
            dict(interface='cli', entry=str(self.real), agent_type='other', model='m2')))
        self.assertNotEqual(seat['independence'], tuple(host['independence']))
        self.assertEqual(rb.check_pair([seat], ['P'], [], host), {'P': list(seat['independence'])})
        self.assertEqual(rb.expand_exclusions([seat], [], host), [])


class FamilyAliasIdentity(unittest.TestCase):
    """Cached plain aliases must report the family token of the file they point at."""

    FAMILIES = ('codex', 'dsh', 'workbuddy', 'codebuddy')

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.real = {}
        for name in self.FAMILIES:
            path = self.root / name
            path.write_bytes(b'fixture')
            path.chmod(0o755)
            self.real[name] = path

    def _alias(self, name, target):
        link = self.root / name
        link.symlink_to(target)
        return link

    def _node(self, path, **over):
        node = dict(interface='cli', entry=str(path), entry_program=str(path),
                    agent_type='', model='m1')
        node.update(over)
        return node

    def test_alias_collapses_on_known_family(self):
        for name in self.FAMILIES:
            alias = self._alias('alias-' + name, self.real[name])
            with self.subTest(family=name):
                token = 'cli:' + pd.source_family(name)
                self.assertEqual(pd.entry_program(self._node(alias)), token)
                self.assertEqual(pd.entry_program(self._node(self.real[name])), token)
                self.assertEqual(pd.independence_pair(self._node(alias)),
                                 pd.independence_pair(self._node(self.real[name])))
        # WorkBuddy and CodeBuddy are one family, so their aliases are one source.
        self.assertEqual(
            pd.entry_program(self._node(self._alias('alias-wb', self.real['workbuddy']))),
            pd.entry_program(self._node(self.real['codebuddy'])))

    def test_alias_matches_explicit_family_token(self):
        for name in self.FAMILIES:
            alias = self._alias('cached-' + name, self.real[name])
            declared = dict(interface='cli', entry='cli:' + name,
                            entry_program='cli:' + pd.source_family(name),
                            agent_type=name, model='m1')
            with self.subTest(family=name):
                self.assertEqual(pd.independence_pair(self._node(alias)),
                                 pd.independence_pair(declared))

    def test_dsh_alias_ignores_model(self):
        alias = self._alias('cached-dsh-twin', self.real['dsh'])
        one = pd.independence_pair(self._node(alias, model='review-model-one'))
        two = pd.independence_pair(self._node(self.real['dsh'], model='review-model-two'))
        self.assertEqual(one, two)
        self.assertEqual(one, ('cli:dsh', ''))

    def test_family_named_loop_is_refused(self):
        nest = self.root / 'nest'
        nest.mkdir()
        for name in self.FAMILIES:
            loop = nest / name
            loop.symlink_to(loop)
            for label, node in (('cached', self._node(loop)),
                                ('declared', self._node(loop, agent_type=name))):
                with self.subTest(link=name, row=label):
                    with self.assertRaises(ValueError):
                        pd.entry_program(node)
                    with self.assertRaises(ValueError):
                        pd.independence_pair(node)
        # Two links pointing at each other are a loop too, family name or not.
        first = nest / 'chain-a'
        second = nest / 'chain-workbuddy'
        first.symlink_to(second)
        second.symlink_to(first)
        for link in (first, second):
            with self.subTest(link=link.name):
                with self.assertRaises(ValueError):
                    pd.entry_program(self._node(link))

    def test_family_named_dangling_link_keeps_its_own_path(self):
        nest = self.root / 'nest'
        nest.mkdir()
        missing = nest / 'codex-target'
        link = nest / 'codex'
        link.symlink_to(missing)
        node = self._node(link)
        self.assertEqual(pd.entry_program(node), str(link))
        self.assertNotEqual(pd.entry_program(node), 'cli:codex')
        self.assertNotEqual(pd.entry_program(node), pd.entry_program(self._node(missing)))
        self.assertFalse(pd._entry_present(link))
        self.assertFalse(pd._entry_present(missing))

    def test_virtual_family_path_keeps_family_token(self):
        virtual = self.root / 'offline' / 'dsh'  # parent directory absent on purpose
        for node in (self._node(virtual), self._node(virtual, agent_type='other'),
                     dict(interface='cli', entry=str(virtual), model='m1')):
            with self.subTest(row=node.get('agent_type', '<none>')):
                self.assertEqual(pd.entry_program(node), 'cli:dsh')
                self.assertFalse(pd._entry_present(virtual))


class ProgramDuplicateIdentity(unittest.TestCase):
    """One verified CLI program cannot hold two seats, whatever the entry spelling.

    The independence key is a single line of text: an alias that resolves to a
    family name carries ``cli:<family>`` while the entity behind it carries the
    bare real path, so two different keys can describe one executable. These
    rows check the program-level cross-check only — the recorded keys, the
    thresholds and the readiness gate are asserted to stay untouched.
    """

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.dsh = self.root / 'dsh-real'
        self.codex = self.root / 'real-cli'
        self.other = self.root / 'other-cli'
        for path in (self.dsh, self.codex, self.other):
            path.write_bytes(b'fixture')
            path.chmod(0o755)

    def _link(self, name, target):
        link = self.root / name
        link.symlink_to(target)
        return link

    def _node(self, node_id, path, cached=True, **over):
        node = dict(node_id=node_id, interface='cli', entry=str(path), model='m1',
                    role='review', enabled=True, test_passed=True, ready_review=True)
        if cached:
            node['entry_program'] = str(path)
        node.update(over)
        node['independence'] = pd.independence_pair(node)
        return node

    def _host(self, host_id, path, model='m1'):
        source = {'interface': 'cli', 'entry': str(path), 'model': model}
        return dict(id=host_id, entry=str(path), model=model,
                    independence=pd.independence_pair(source))

    def test_pool_pair_same_program_refused(self):
        alias = self._link('dsh', self.dsh)
        for cached in (True, False):
            with self.subTest(cached=cached):
                one = self._node('P1', alias, cached=cached)
                two = self._node('P2', self.dsh, cached=cached, agent_type='other')
                # Two different keys for one program: the key alone cannot rule it out.
                self.assertNotEqual(tuple(one['independence']), tuple(two['independence']))
                self.assertTrue(pd.program_conflict(one, two))
                with self.assertRaises(ValueError):
                    rb.check_pair([one, two], ['P1', 'P2'], [])

    def test_family_named_alias_refused(self):
        for link_name, real in (('codex', self.codex), ('workbuddy', self.codex)):
            alias = self._link(link_name, real)
            with self.subTest(alias=link_name):
                one = self._node('P1', alias)
                two = self._node('P2', real, agent_type='other')
                self.assertEqual(pd.entry_program(one), 'cli:' + pd.source_family(link_name))
                self.assertTrue(pd.program_conflict(one, two))
                with self.assertRaises(ValueError):
                    rb.check_pair([one, two], ['P1', 'P2'], [])

    def test_dsh_alias_different_model_refused(self):
        alias = self._link('dsh', self.dsh)
        one = self._node('P1', alias, model='review-model-one')
        two = self._node('P2', self.dsh, agent_type='other', model='review-model-two')
        self.assertTrue(pd.program_conflict(one, two))
        with self.assertRaises(ValueError):
            rb.check_pair([one, two], ['P1', 'P2'], [])

    def test_pool_seat_and_same_program_host_refused(self):
        alias = self._link('dsh', self.dsh)
        seat = self._node('P1', alias)
        with self.assertRaises(ValueError):
            rb.check_pair([seat], ['P1'], [], self._host('host', self.dsh))

    def test_same_program_different_model_allowed(self):
        # Non-DSH: one program with two different models stays two seats.
        link = self._link('other-alias', self.other)
        one = self._node('P1', link, model='model-one')
        two = self._node('P2', self.other, model='model-two')
        self.assertEqual(pd.entry_program(one), pd.entry_program(two))
        self.assertFalse(pd.program_conflict(one, two))
        self.assertEqual(rb.check_pair([one, two], ['P1', 'P2'], []),
                         {'P1': list(one['independence']), 'P2': list(two['independence'])})

    def test_third_independent_node_still_selected(self):
        alias = self._link('dsh', self.dsh)
        nodes = [self._node('P1', alias), self._node('P2', self.dsh, agent_type='other'),
                 self._node('P3', self.other)]
        decision = pd.select_reviewers(nodes)
        self.assertEqual(decision['route'], 'run')
        self.assertEqual([node['node_id'] for node in decision['reviewers']], ['P1', 'P3'])
        self.assertFalse(decision['host'])

    def test_duplicate_only_pool_reports_same_entry(self):
        alias = self._link('dsh', self.dsh)
        decision = pd.select_reviewers([self._node('P1', alias),
                                        self._node('P2', self.dsh, agent_type='other')])
        self.assertEqual(decision['route'], 'blocked')
        self.assertEqual(decision['message'], pd.SAME_ENTRY)
        self.assertEqual(len(decision['reviewers']), 1)

    def test_author_alias_excluded(self):
        alias = self._link('dsh', self.dsh)
        author = self._node('P1', alias)
        entity = self._node('P2', self.dsh, agent_type='other')
        third = self._node('P3', self.other)
        nodes = [author, entity, third]
        self.assertEqual(rb.expand_exclusions(nodes, ['P1'], None), ['P1', 'P2'])
        self.assertEqual(rb.expand_exclusions(nodes, ['P1'], third), ['P1', 'P2'])
        with self.assertRaises(ValueError):
            rb.expand_exclusions(nodes, ['P1'], self._host('host', alias))
        # A seat that only shares a program with a bystanding node stays usable.
        self.assertEqual(rb.expand_exclusions(nodes, [], None), [])

    def test_two_pool_release_acceptance_refused(self):
        alias = self._link('dsh', self.dsh)
        nodes = [self._node('P1', alias), self._node('P2', self.dsh, agent_type='other')]
        ok, reason = pd.release_acceptance(self._evidence(['P1', 'P2']), nodes)
        self.assertFalse(ok)
        self.assertEqual(reason, '结论的入口程序和模型不是彼此独立')

    def test_release_acceptance_keeps_independent_pair(self):
        alias = self._link('dsh', self.dsh)
        nodes = [self._node('P1', alias), self._node('P2', self.dsh, agent_type='other'),
                 self._node('P3', self.other)]
        self.assertEqual(pd.release_acceptance(self._evidence(['P1', 'P3']), nodes), (True, ""))
        self.assertEqual(pd.release_acceptance(self._evidence(['P1', 'P2']), nodes)[0], False)

    def test_unverifiable_entries_have_no_program_identity(self):
        virtual = self.root / 'not-installed' / 'dsh'
        dangling = self._link('gone-link', self.root / 'absent-target')
        for label, path in (('virtual', virtual), ('dangling', dangling)):
            with self.subTest(row=label):
                node = self._node('V', path)
                self.assertIsNone(pd.program_identity(node))
                self.assertFalse(pd.program_conflict(node, self._node('W', self.dsh)))
                self.assertFalse(pd._entry_present(path))

    def _file(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fixture')
        path.chmod(0o755)
        return path

    def _scored(self, node_id, path, points, recent, last, **over):
        node = self._node(node_id, path, **over)
        node['weekly_score'] = {'points': points}
        node['recent_role_samples'] = recent
        node['last_role_dispatch'] = last
        return node

    def _five(self):
        """A alias of B, C another codex file, D and E independent programs."""
        other_codex = self._file('family/codex')
        alias = self._link('codex', self.codex)
        return (
            self._scored('A', alias, 9, 4, 1),
            self._scored('B', self.codex, 8, 0, 1, agent_type='other'),
            self._scored('C', other_codex, 7, 5, 1),
            self._scored('D', self.other, 6, 5, 10),
            self._scored('E', self._file('e-cli'), 1, 0, 8),
        )

    def test_three_node_pool_blocks_without_duplicate_pair(self):
        a, b, c, _d, _e = self._five()
        decision = pd.select_reviewers([a, b, c])
        self.assertEqual(decision['route'], 'blocked')
        self.assertEqual(decision['message'], pd.SAME_ENTRY)
        self.assertEqual([node['node_id'] for node in decision['reviewers']], ['A'])

    def test_four_node_pool_second_seat_skips_alias(self):
        a, b, c, d, _e = self._five()
        decision = pd.select_reviewers([a, b, c, d])
        self.assertEqual(decision['route'], 'run')
        self.assertEqual([node['node_id'] for node in decision['reviewers']], ['A', 'D'])

    def test_four_node_pool_second_seat_prefers_low_sample(self):
        a, b, _c, d, e = self._five()
        decision = pd.select_reviewers([a, b, d, e])
        self.assertEqual(decision['route'], 'run')
        self.assertEqual([node['node_id'] for node in decision['reviewers']], ['A', 'E'])

    def test_five_node_pool_skips_alias_and_family(self):
        a, b, c, d, e = self._five()
        decision = pd.select_reviewers([a, b, c, d, e])
        self.assertEqual(decision['route'], 'run')
        self.assertEqual([node['node_id'] for node in decision['reviewers']], ['A', 'E'])

    @staticmethod
    def _evidence(ids):
        conclusions = [dict(node_id=node_id, passed=True, prompt_sha256='prompt',
                            manifest_sha256='manifest', source='pool') for node_id in ids]
        return dict(frozen_prompt_sha256='prompt', source_manifest_sha256='manifest',
                    conclusions=conclusions,
                    execution=dict(author_ids=[], executor_ids=[], checked_idle_ids=[]))


class HostVoteEntryIdentity(unittest.TestCase):
    """The host vote is re-checked against the program the frozen record names.

    ``release_acceptance`` used to key a host vote only by ``host:<id>`` + model,
    so a pool seat and the host could be one executable, and ``gate_node``
    dropped the entry before the gate so a verified pool program had nothing to
    compare with. When the frozen snapshot the upstream host-vote validator
    checked (``task.execution_snapshot_json`` → ``review_context.host``) claims a
    host, all three of id/entry/model must be present and the vote's id and model
    must be the record's; only then are entry/model compared. The conclusion is
    never a source for the identity. Program-level duplicates are the original
    ``program_identity``/``program_conflict``; the recorded source identity
    covers a family token, which is not an absolute path. Evidence with no
    frozen host block keeps its previous behaviour. Rows live in
    ``docs/truth-tables/phase2-entry-identity.md`` (宿主票入口身份段).
    """

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        self.codex = self._file('real-codex')
        self.other = self._file('other-cli')
        self.dsh = self._file('dsh-real')

    def _file(self, name):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fixture')
        path.chmod(0o755)
        return path

    def _link(self, name, target):
        link = self.root / name
        link.symlink_to(target)
        return link

    def _node(self, node_id, path, *, model='m1', cached=True, agent_type='other'):
        node = dict(node_id=node_id, interface='cli', entry=str(path), model=model,
                    role='review', enabled=True, test_passed=True, ready_review=True,
                    agent_type=agent_type)
        if cached:
            node['entry_program'] = str(path)
        node['independence'] = pd.independence_pair(node)
        return node

    @staticmethod
    def _gated(*nodes):
        """Exactly the pool rows build_release hands release_acceptance."""
        return [pd.gate_node(node) for node in nodes]

    @staticmethod
    def _frozen_task(host):
        """A completed task row: the frozen snapshot is what the gate reads."""
        snapshot = {
            'prompt': 'TEST 发布验收',
            'source_manifest_sha256': 'manifest',
            'review_context': {'work_task_id': 'work-1', 'host': host,
                               'release_acceptance': True},
            'needs_review': True,
        }
        return {'id': 'task-1', 'prompt': 'TEST 发布验收',
                'execution_snapshot_json': json.dumps(snapshot, ensure_ascii=False)}

    @staticmethod
    def _evidence(pool_ids, *, task=None, host_id='host-a', host_model='m1'):
        bound = {'prompt_sha256': 'prompt', 'manifest_sha256': 'manifest'}
        evidence = {
            'frozen_prompt_sha256': 'prompt',
            'source_manifest_sha256': 'manifest',
            'conclusions': [dict(source='pool', node_id=node_id, passed=True, **bound)
                            for node_id in pool_ids]
            + [dict(source='host', host_id=host_id, passed=True, model=host_model, **bound)],
            'execution': {'author_ids': [], 'executor_ids': [],
                          'checked_idle_ids': [host_id]},
        }
        if task is not None:
            evidence['task'] = task
        return evidence

    def test_pool_alias_and_real_path_host_refused(self):
        """Row: pool entry is an alias of the host's real program, one model."""
        nodes = self._gated(self._node('P1', self._link('codex', self.codex)))
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.codex), 'model': 'm1'})
        ok, reason = pd.release_acceptance(self._evidence(['P1'], task=task), nodes)
        self.assertFalse(ok)
        self.assertEqual(reason, '结论的入口程序和模型不是彼此独立')
        # The family token spelling is the same source as the verified file: the
        # token is not an absolute path, so only the recorded identity sees it.
        token = self._gated(dict(self._node('P1', 'cli:codex', agent_type='codex')))
        real = self._file('family/codex')
        task = self._frozen_task({'id': 'host-a', 'entry': str(real), 'model': 'm1'})
        self.assertEqual(pd.entry_program(token[0]), pd.entry_program(
            dict(interface='cli', entry=str(real), agent_type='codex')))
        self.assertFalse(pd.release_acceptance(self._evidence(['P1'], task=task), token)[0])
        # The unaliased pool row behind the same verified program is refused too.
        direct = self._gated(self._node('P1', self.codex))
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.codex), 'model': 'm1'})
        self.assertFalse(pd.release_acceptance(self._evidence(['P1'], task=task), direct)[0])

    def test_gate_node_keeps_the_entry_the_gate_needs(self):
        """Row: the pool row keeps its real entry through the gate."""
        alias = self._link('codex', self.codex)
        node = self._node('P1', alias)
        gated = pd.gate_node(node)
        self.assertEqual(set(gated), {'node_id', 'enabled', 'test_passed', 'independence',
                                      'entry', 'entry_program', 'model', 'agent_type',
                                      'interface'})
        # The four frozen keys keep exactly their old meaning and values.
        for key in ('node_id', 'enabled', 'test_passed', 'independence'):
            self.assertEqual(gated[key], node[key])
        self.assertEqual(gated['entry'], str(alias))
        self.assertEqual(gated['entry_program'], str(alias))
        self.assertEqual(gated['model'], 'm1')
        self.assertEqual(gated['agent_type'], 'other')
        self.assertEqual(gated['interface'], 'cli')
        # The second gate (build_release re-gates the payload rows) is a no-op.
        self.assertEqual(pd.gate_node(gated), gated)
        # A stored row with no entry keeps its old four-key shape, not an error.
        legacy = {key: node[key] for key in
                  ('node_id', 'enabled', 'test_passed', 'independence')}
        self.assertEqual(pd.gate_node(legacy), legacy)
        # With the entry kept, the host conflict is still recognised at the gate.
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.codex), 'model': 'm1'})
        self.assertFalse(pd.release_acceptance(self._evidence(['P1'], task=task),
                                               [gated])[0])

    def test_frozen_snapshot_not_the_conclusion_supplies_the_host_entry(self):
        """Row: a real task's frozen record, not a hand-written conclusion."""
        nodes = self._gated(self._node('P1', self._link('codex', self.codex)))
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.codex), 'model': 'm1'})
        # A hand-written entry on the conclusion cannot launder the seat...
        evidence = self._evidence(['P1'], task=task)
        evidence['conclusions'][1]['entry'] = str(self.other)
        evidence['conclusions'][1]['entry_program'] = str(self.other)
        self.assertFalse(pd.release_acceptance(evidence, nodes)[0])
        # ...and the frozen record decides, not the wording of the conclusion.
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.other), 'model': 'm1'})
        evidence = self._evidence(['P1'], task=task)
        evidence['conclusions'][1]['entry'] = str(self.codex)
        self.assertEqual(pd.release_acceptance(evidence, nodes), (True, ''))
        # The record read is the task's own snapshot content, all three fields.
        self.assertEqual(pd.frozen_host_identity({'task': self._frozen_task(
            {'id': 'host-a', 'entry': str(self.codex), 'model': 'm1'})}),
            {'id': 'host-a', 'entry': str(self.codex), 'model': 'm1'})
        self.assertIsNone(pd.frozen_host_identity({'task': {'id': 'task-1'}}))

    def test_independent_pool_and_host_program_allowed(self):
        """Row: a genuinely different host program keeps the normal task alive."""
        nodes = self._gated(self._node('P1', self._link('codex', self.codex)))
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.other), 'model': 'm1'})
        self.assertEqual(pd.release_acceptance(self._evidence(['P1'], task=task), nodes),
                         (True, ''))
        # One program with two different models stays two seats for a non-DSH CLI.
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.codex), 'model': 'm2'})
        self.assertEqual(pd.release_acceptance(
            self._evidence(['P1'], task=task, host_model='m2'), nodes), (True, ''))
        # The released host-vote fixture shape stays accepted: the host entry is
        # a family token and the pool entry another one, so nothing is comparable
        # at the path level and the old key rule decides.
        tokens = self._gated(self._node('south-node', 'cli:codex'))
        task = self._frozen_task({'id': 'host-a', 'entry': 'cli:host',
                                  'model': 'review-model'})
        self.assertEqual(pd.release_acceptance(
            self._evidence(['south-node'], task=task, host_model='review-model'), tokens),
            (True, ''))

    def test_host_id_must_match_the_frozen_record(self):
        """Row: the vote's host id must be the one the record names."""
        nodes = self._gated(self._node('P1', self._link('codex', self.codex)))
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.other), 'model': 'm1'})
        evidence = self._evidence(['P1'], task=task, host_id='host-b')
        ok, reason = pd.release_acceptance(evidence, nodes)
        self.assertFalse(ok)
        self.assertEqual(reason, '宿主票的宿主身份和冻结记录不一致')
        self.assertTrue(pd.release_acceptance(self._evidence(['P1'], task=task), nodes)[0])

    def test_dsh_host_and_pool_alias_conflict_ignoring_model(self):
        """Row: DSH is one source whatever the model, host side included."""
        pool_alias = self._link('dsh', self.dsh)
        nodes = self._gated(self._node('P1', pool_alias, model='model-one'))
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.dsh),
                                  'model': 'model-two'})
        evidence = self._evidence(['P1'], task=task, host_model='model-two')
        self.assertFalse(pd.release_acceptance(evidence, nodes)[0])
        # The two recorded keys really are different: only the program is shared.
        self.assertNotEqual(
            tuple(nodes[0]['independence']),
            tuple(pd.independence_pair(
                pd.host_vote_program_node(pd.frozen_host_identity(evidence)))))

    def test_frozen_host_without_entry_is_refused(self):
        """Row: a frozen record that only names id+model is not a second seat."""
        nodes = self._gated(self._node('P1', self._link('codex', self.codex)))
        # The build-release shape the review round reproduced: host has no entry.
        task = self._frozen_task({'id': 'host-a', 'model': 'm1'})
        self.assertIsNotNone(pd.frozen_host_identity({'task': task}))
        ok, reason = pd.release_acceptance(self._evidence(['P1'], task=task), nodes)
        self.assertFalse(ok)
        self.assertIn('宿主身份不完整', reason)
        self.assertIn('entry', reason)
        for host, field in (({'id': 'host-a', 'entry': str(self.other)}, 'model'),
                            ({'entry': str(self.other), 'model': 'm1'}, 'id')):
            with self.subTest(missing=field):
                ok, reason = pd.release_acceptance(
                    self._evidence(['P1'], task=self._frozen_task(host)), nodes)
                self.assertFalse(ok)
                self.assertIn(field, reason)
        # A complete record keeps its verdict even with extra keys in the block.
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.other),
                                  'model': 'm1', 'worked': False})
        self.assertEqual(pd.release_acceptance(self._evidence(['P1'], task=task), nodes),
                         (True, ''))
        # ...and a real alias conflict in that same shape is still refused.
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.codex),
                                  'model': 'm1', 'worked': False})
        self.assertFalse(pd.release_acceptance(self._evidence(['P1'], task=task), nodes)[0])

    def test_blank_frozen_host_entry_is_refused(self):
        """Row: an empty or whitespace-only frozen entry cannot be verified."""
        nodes = self._gated(self._node('P1', self._link('codex', self.codex)))
        for blank in ('', '   ', '\t '):
            with self.subTest(entry=repr(blank)):
                task = self._frozen_task({'id': 'host-a', 'entry': blank, 'model': 'm1'})
                self.assertEqual(pd.frozen_host_identity({'task': task})['entry'], '')
                ok, reason = pd.release_acceptance(self._evidence(['P1'], task=task), nodes)
                self.assertFalse(ok)
                self.assertIn('宿主身份不完整', reason)

    def test_frozen_host_model_must_match_the_vote(self):
        """Row: the vote's model is the frozen record's model, blanks refused."""
        nodes = self._gated(self._node('P1', self._link('codex', self.codex)))
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.other), 'model': 'm1'})
        ok, reason = pd.release_acceptance(self._evidence(['P1'], task=task, host_model='m2'),
                                           nodes)
        self.assertFalse(ok)
        self.assertIn('模型和冻结记录不一致', reason)
        self.assertFalse(pd.release_acceptance(
            self._evidence(['P1'], task=task, host_model='   '), nodes)[0])
        # Surrounding blanks on one and the same model are not a difference.
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.other), 'model': ' M1 '})
        self.assertEqual(pd.release_acceptance(
            self._evidence(['P1'], task=task, host_model='M1 '), nodes), (True, ''))

    def test_unverifiable_host_entry_is_not_a_second_seat(self):
        """Row: a host entry that cannot be verified at all refuses the vote."""
        loop = self.root / 'loop'
        loop.symlink_to(loop)
        nodes = self._gated(self._node('P1', self.codex))
        task = self._frozen_task({'id': 'host-a', 'entry': str(loop), 'model': 'm1'})
        ok, reason = pd.release_acceptance(self._evidence(['P1'], task=task), nodes)
        self.assertFalse(ok)
        self.assertEqual(reason, '宿主入口身份无法核实，不能算独立一票')

    def test_legacy_evidence_and_extra_fields_stay_compatible(self):
        """Row: records with no host block keep working; extra fields decide nothing."""
        nodes = self._gated(self._node('P1', self._link('codex', self.codex)))

        def task_with(context, raw=None):
            snapshot = {'prompt': 'TEST 发布验收', 'source_manifest_sha256': 'manifest',
                        'review_context': context, 'needs_review': True}
            return {'id': 'task-1',
                    'execution_snapshot_json': raw if raw is not None
                    else json.dumps(snapshot, ensure_ascii=False)}

        base_context = {'work_task_id': 'work-1', 'release_acceptance': True}
        shapes = {
            'no task at all': None,
            'no host block': task_with(base_context),
            'host is null': task_with(dict(base_context, host=None)),
            'host block unusable (bare string)': task_with(dict(base_context, host='host-a')),
            'snapshot undecodable': task_with(base_context, raw='{not json'),
        }
        for label, task in shapes.items():
            with self.subTest(shape=label):
                # Historical helper output and compressed settlement shapes: no
                # frozen claim, so the vote keeps its old host:<id> + model key
                # and is neither refused nor given a program check.
                evidence = self._evidence(['P1'], task=task)
                self.assertIsNone(pd.frozen_host_identity(evidence))
                self.assertEqual(pd.release_acceptance(evidence, nodes), (True, ''))
                # Extra fields alongside them stay inert, in both directions.
                self.assertEqual(pd.release_acceptance(
                    dict(evidence, host_entry=str(self.codex),
                         host={'id': 'host-a', 'entry': str(self.codex), 'model': 'm1'}),
                    nodes), (True, ''))

        # Extra fields are never a second validation path: a conflict the frozen
        # record shows is still refused, whatever else the evidence carries.
        task = self._frozen_task({'id': 'host-a', 'entry': str(self.codex), 'model': 'm1'})
        evidence = self._evidence(['P1'], task=task)
        evidence['host_entry'] = str(self.other)
        evidence['snapshot'] = {'review_context': {'host': {
            'id': 'host-a', 'entry': str(self.other), 'model': 'm1'}}}
        evidence['conclusions'][1]['entry_program'] = str(self.other)
        self.assertFalse(pd.release_acceptance(evidence, nodes)[0])

    def test_repository_pool_dispatch_host_evidence_shape_still_accepted(self):
        """Non-regression: the evidence tests/test_pool_dispatch.py asserts True for."""
        bound = {'prompt_sha256': 'p', 'manifest_sha256': 'm'}
        nodes = [{'node_id': 'north-node', 'enabled': True, 'test_passed': True,
                  'independence': ('cli:codex', 'alpha')}]
        evidence = {
            'frozen_prompt_sha256': 'p', 'source_manifest_sha256': 'm',
            'conclusions': [
                dict(source='pool', node_id='north-node', passed=True, **bound),
                dict(source='host', host_id='host-a', passed=True, model='grok', **bound)],
            'execution': {'author_ids': [], 'executor_ids': [], 'checked_idle_ids': ['host-a']},
            'pool_nodes': nodes,
        }
        self.assertTrue(pd.release_acceptance(evidence, nodes)[0])
        two_hosts = dict(evidence, conclusions=[
            dict(source='host', host_id='host-a', passed=True, model='a', **bound),
            dict(source='host', host_id='host-b', passed=True, model='b', **bound)])
        self.assertFalse(pd.release_acceptance(two_hosts, nodes)[0])
        author = dict(evidence, execution={'author_ids': ['host-a'], 'executor_ids': [],
                                           'checked_idle_ids': ['host-a']})
        self.assertFalse(pd.release_acceptance(author, nodes)[0])


if __name__ == '__main__':
    unittest.main()
