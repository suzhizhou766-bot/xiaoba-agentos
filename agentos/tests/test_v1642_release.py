"""Monitor UI classification, lineage, and fixed destination installation."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_release_policy as fixture

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('director', ROOT/'scripts/install_monitor_director.py')
director = importlib.util.module_from_spec(spec)
spec.loader.exec_module(director)


class UiPolicy(fixture.PolicyTestCase):
    def check(self, name, old, new, expected, mixed=False):
        a, b = self.source_pair()
        for side, text in ((a, old), (b, new)):
            side.write('src/' + name, text)
            if side is b and mixed:
                side.write('src/xiaoba_agentos/dispatch.py', 'enabled = False')
            side.rebuild_manifest()
        r = self.classify(a.root, b.root)
        self.assertTrue(r['ok'], r['problems'])
        self.assertEqual(expected, r['calculated_tier'], r['changes'])

    def test_panel_geometry(self):
        self.check('xiaoba_monitor_shared/tools/aurora-glass.css',
                   '.card{gap:4px}', '.card{gap:7px;border-radius:27px}', 'patch')

    def test_heading_and_glass(self):
        self.check('xiaoba_monitor_shared/director.html',
                   '<h2>场景</h2><style>.a{color:red}</style>',
                   '<h2>镜头场景</h2><style>.a{color:blue}</style>', 'patch')

    def test_inline_layout(self):
        self.check('xiaoba_monitor_shared/director.html', '<main style="gap:2px"></main>',
                   '<main style="gap:4px"></main>', 'patch')

    def test_add_paint_without_data_calls(self):
        self.check('xiaoba_review/page.js', 'function f(){el.style.top="1px";}',
                   'function f(){el.style.top="1px";el.style.margin="4px";}', 'patch')

    def test_paint_statement_may_not_hide_write(self):
        self.check('xiaoba_review/page.js', 'function f(){el.style.top="1px";}',
                   'function f(){el.style.top="1px";el.style.margin=send();}', 'regular')

    def test_business_style(self):
        old = 'function store(record){record.style.color="green";commit(record)}'
        self.check('xiaoba_review/page.js', old, old.replace('green', 'red'), 'regular')

    def test_action_visibility(self):
        old = 'function render(rcSave){rcSave.style.display="none"}'
        self.check('xiaoba_review/page.js', old, old.replace('none', 'block'), 'regular')

    def test_assignment_as_argument(self):
        old = 'function render(el){save(el.style.top="1px")}'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_style_as_return(self):
        old = 'function render(el){return el.style.top="1px"}'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_display_only(self):
        old = 'function paint(el){el.style.top="1px"}'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'patch')

    def test_visual_scroll(self):
        old = 'function show(el){el.scrollIntoView({block:"start"})}'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'patch')

    def test_style_then_persist(self):
        old = 'function paint(el){el.style.top="1px";commit(el)}'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_style_readback(self):
        old = 'function f(){el.style.top="1px";save(el.style.top)}'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_protected_dom_origin(self):
        old = 'const el=document.getElementById("rcSave");el.style.color="green";'
        self.check('xiaoba_review/page.js', old, old.replace('green', 'red'), 'regular')

    def test_visual_dom_origin(self):
        old = 'const band=document.querySelector(".ribbon");band.style.top="1px";'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'patch')

    def test_object_aliased_to_element(self):
        old = 'const el=record;el.style.top="1px";'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_called_with_record(self):
        old = 'function paint(el){el.style.top="1px"}paint(record);commit(record)'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_branch_uses_write(self):
        old = 'if(el.style.top="1px"){save()}'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_call_as_value(self):
        old = 'save(el.setAttribute("x",1))'
        self.check('xiaoba_review/page.js', old, old.replace('"x",1', '"x",2'), 'regular')

    def test_disguised_method(self):
        old = 'record.scrollIntoView({block:"start"});commit(record)'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_non_style_write(self):
        old = 'function f(){el.style.color="red";record.style.color="red"}'
        self.check('xiaoba_review/page.js', old, old.replace('record.style.color="red"', 'record.style.color="blue"'), 'regular')

    def test_add_data_write(self):
        old = 'function f(){el.style.color="red";save(el)}'
        self.check('xiaoba_review/page.js', old, old.replace('save(el)', 'el.style.top="1px";save(el)'), 'regular')

    def test_disable_pointer(self):
        old = '.toolbar{pointer-events:auto}'
        self.check('xiaoba_review/agent-pool.css', old, old.replace('auto', 'none'), 'regular')

    def test_hide_display(self):
        old = '.toolbar{display:grid}'
        self.check('xiaoba_review/agent-pool.css', old, old.replace('grid', 'none'), 'regular')

    def test_hide_opacity(self):
        old = '.toolbar{opacity:1}'
        self.check('xiaoba_review/agent-pool.css', old, old.replace('opacity:1', 'opacity:0'), 'regular')

    def test_keep_opacity(self):
        old = '.card{opacity:.95;gap:2px}'
        self.check('xiaoba_review/agent-pool.css', old, old.replace('gap:2px', 'gap:4px'), 'patch')

    def test_receiver_b1_a(self):
        old = 'function paint(el){el.scrollIntoView({block:"start"});commit(el)}'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_b1_b(self):
        old = 'function f(){record.focus(),record.scrollIntoView({block:"start"});commit(record)}'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_alias(self):
        old = 'const el=record;el.scrollIntoView({block:"start"});'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_indirect(self):
        old = 'function paint(el){el.scrollIntoView({block:"start"})}paint(record);commit(record);'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_readback(self):
        old = 'function paint(el){el.setAttribute("x",1);commit(el)}'
        self.check('xiaoba_review/page.js', old, old.replace('1', '2'), 'regular')

    def test_receiver_animation(self):
        old = 'function f(card){card.animate([{top:"2px"}],{duration:12});commit(card)}'
        self.check('xiaoba_review/page.js', old, old.replace('2px', '3px'), 'regular')

    def test_receiver_fakesvg(self):
        old = 'function mk(t,x){save(x)}mk("text",{x:2})'
        self.check('xiaoba_review/page.js', old, old.replace('2', '3'), 'regular')

    def test_receiver_css(self):
        old = 'const workbenchStyle=":root[data-ag-workbench]{gap:4px}";commit(workbenchStyle)'
        self.check('xiaoba_review/page.js', old, old.replace('4px', '5px'), 'regular')

    def test_receiver_shader(self):
        old = 'const LG_FS="#version 300 es\\nconst float a=1.5;";save(LG_FS)'
        self.check('xiaoba_review/page.js', old, old.replace('1.5', '1.6'), 'regular')

    def test_receiver_computed(self):
        old = 'function f(el){el.style.top="1px";commit(data[el])}'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_receiver_restore_then_commit(self):
        old = 'function f(el){el.focus();el.scrollIntoView({block:"start"});save(el)}'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_return_read(self):
        old = 'function show(el){el.scrollIntoView({block:"start"});return el}'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_computed_receiver(self):
        old = 'data[el].scrollIntoView({block:"start"})'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_mixed_binding(self):
        old = 'const el=document.querySelector(".list");el.scrollIntoView({block:"start"});persist(el)'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_persist_closure(self):
        old = 'function show(el){el.scrollIntoView({block:"start"});queue(()=>persist(el))}'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_data_by_arguments(self):
        old = 'function paint(el){el.style.top="1px";save(arguments[0])}'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_receiver_fake_dom(self):
        old = 'function f(document){const el=document.createElement("p");el.style.top="1px"}'
        self.check('xiaoba_review/page.js', old, old.replace('1px', '2px'), 'regular')

    def test_receiver_direct_method_nested(self):
        old = 'function f(el){store(el.scrollIntoView({block:"start"}))}'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_factory_in_store(self):
        old = 'function mk(t,p,g){save(p);return g}function paint(){const t=mk("text",{x:3},g);t.textContent="title";}'
        self.check('xiaoba_review/page.js', old, old.replace('x:3', 'x:4'), 'regular')

    def test_receiver_protected_origin(self):
        old = 'const el=document.querySelector(".choice");el.scrollIntoView({block:"start"})'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_nested_helper(self):
        old = 'function show(el){el.scrollIntoView({block:"start"});store(state)}'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'regular')

    def test_receiver_dom_scroll(self):
        old = 'const list=document.querySelector(".list");list.scrollIntoView({block:"start"});'
        self.check('xiaoba_review/page.js', old, old.replace('start', 'center'), 'patch')

    def test_receiver_dom_animation(self):
        old = 'const tile=document.createElement("div");tile.animate([{top:"8px"}],{duration:200});'
        self.check('xiaoba_review/page.js', old, old.replace('200', '240'), 'patch')

    def test_receiver_dom_svg(self):
        old = 'const icon=document.querySelector("svg");icon.setAttribute("x",21);'
        self.check('xiaoba_review/page.js', old, old.replace('21', '22'), 'patch')

    def test_svg_and_scroll(self):
        self.check('xiaoba_review/agent-pool-native.js',
                   'mk("text",{x:p.x+21});el.scrollIntoView({block:"start"});',
                   'mk("text",{x:p.x+28});el.scrollIntoView({block:"nearest"});', 'patch')

    def test_shader_constants(self):
        self.check('xiaoba_monitor_shared/tools/aurora-glass.js',
                   'const LG_FS=`#version 300 es\nconst float a=1.55;`;',
                   'const LG_FS=`#version 300 es\nconst float a=1.45;`;', 'patch')

    def test_data_in_same_script(self):
        self.check('xiaoba_review/agent-pool-native.js',
                   'el.style.top="1px";fetch("/a");', 'el.style.top="2px";fetch("/b");', 'regular')

    def test_attributes_and_events(self):
        self.check('xiaoba_monitor_shared/director.html',
                   '<h2>看板</h2>', '<h2 onclick="send()">镜头</h2>', 'regular')

    def test_storage_write(self):
        self.check('xiaoba_review/page.js', 'localStorage.setItem("id","a")',
                   'localStorage.setItem("id","b")', 'regular')

    def test_remote_reference(self):
        self.check('xiaoba_review/agent-pool.css', '.a{color:red}',
                   '.a{background:url(https://example.invalid/a)}', 'regular')

    def test_protected_labels(self):
        self.check('xiaoba_monitor_shared/director.html', '<button>批准</button>',
                   '<button>取消</button>', 'regular')

    def test_mixed_code(self):
        self.check('xiaoba_review/agent-pool.css', '.a{color:red}', '.a{color:blue}', 'regular', True)

    def test_unknown_script(self):
        self.check('xiaoba_review/page.js', 'el.style.top="1px"', 'el.style.top=readData()', 'regular')

    def test_unavailable_parser(self):
        with patch('subprocess.run', side_effect=OSError()):
            self.check('xiaoba_review/page.js', 'el.style.top="1px"', 'el.style.top="2px"', 'regular')

    def test_no_css_action_hiding(self):
        self.check('xiaoba_review/agent-pool.css', '#rcSave{color:red}',
                   '#rcSave{display:none}', 'regular')


class Lineage(unittest.TestCase):
    def test_history(self):
        records = json.loads((ROOT/'docs/HISTORY_VERSIONS.json').read_bytes())['records']
        i = next(i for i,r in enumerate(records) if r['version']=='v1.6.42')
        data = json.dumps(records[:i], ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
        self.assertEqual(hashlib.sha256(data).hexdigest(),
                         '53d08e8d4733a08a397bd82ea68e98fa45832465048749e02ea1d44920b5df99')
        self.assertEqual(records[i]['status'], 'candidate')
        self.assertNotIn('result',records[i]['tests'])
        if i == len(records)-1:
            from ui_predecessor import previous_listing
            version, old = previous_listing()
            self.assertEqual(version, '1.6.41')
            self.assertEqual(hashlib.sha256(old).hexdigest(),
                             '97cb02a5f230fe77c3e51323ebcffd5b6c8b03c3f3a9c9cc894d53b05f8dca67')
            ui = json.loads((ROOT/'src/xiaoba_agentos/review_ui_assets/manifest.json').read_bytes())
            expected = json.loads(old)
            for row in expected['files']:
                row['before_sha256'] = row['after_sha256']
                if row['asset'] in ('xiaoba-monitor.html','monitor-review-center.js'):
                    row['after_sha256'] = next(r['after_sha256'] for r in ui['files'] if r['asset']==row['asset'])
            self.assertEqual(expected,ui)


class DirectorInstall(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        project, monitor, src = root/'project', root/'monitor', root/'source'
        def emit(f, data):
            f.parent.mkdir(exist_ok=True,parents=True)
            f.write_bytes(data)
            return director.digest(data)
        def encoded(d):
            return json.dumps(d).encode()
        self.page = monitor/'director.html'
        old = encoded({'files':{director.ASSET:emit(self.page,b'old')}})
        before = emit(project/'.runtime/releases/v1.6.41/agentos/SOURCE_MANIFEST.json',old)
        self.active = project/'SOURCE_MANIFEST.json'
        emit(self.active,old)
        self.new = encoded({'files':{
            director.ASSET:emit(src/director.ASSET,b'new'),
            'docs/DEPLOYMENT.json':emit(src/'docs/DEPLOYMENT.json',encoded({'from_source_manifest_sha256':before})),
            'docs/HISTORY_VERSIONS.json':emit(src/'docs/HISTORY_VERSIONS.json',
                encoded({'records':[{'version':'v1.6.41'},{'version':'v1.6.42'}]}))}})
        current = emit(src/'SOURCE_MANIFEST.json',self.new)
        self.args = (project,monitor,src,before,current)

    def test_plan_mismatch_then_switch_and_idempotence(self):
        self.assertTrue(director.install(*self.args)['changed'])
        with self.assertRaises(ValueError):
            director.install(*self.args,apply=True)
        self.assertEqual(self.page.read_bytes(),b'old')
        self.active.write_bytes(self.new)
        self.assertTrue(director.install(*self.args,apply=True)['changed'])
        self.assertEqual(self.page.read_bytes(),b'new')
        self.assertFalse(director.install(*self.args,apply=True)['changed'])

    def test_destination_drift(self):
        self.active.write_bytes(self.new)
        self.page.write_bytes(b'user changes')
        with self.assertRaises(ValueError):
            director.install(*self.args,apply=True)
        self.assertEqual(self.page.read_bytes(),b'user changes')

    def test_source_drift(self):
        self.active.write_bytes(self.new)
        (self.args[2]/director.ASSET).write_bytes(b'wrong')
        with self.assertRaises(ValueError):
            director.install(*self.args,apply=True)
        self.assertEqual(self.page.read_bytes(),b'old')

    def test_destination_symlink(self):
        original = self.page.with_name('other.html')
        self.page.rename(original)
        self.page.symlink_to(original)
        with self.assertRaises(ValueError):
            director.install(*self.args)
        self.assertEqual(original.read_bytes(),b'old')

    def test_interrupted_replace_leaves_previous_page(self):
        self.active.write_bytes(self.new)
        with patch.object(director.os, 'replace', side_effect=OSError()):
            with self.assertRaises(OSError):
                director.install(*self.args,apply=True)
        self.assertEqual(self.page.read_bytes(),b'old')
        self.assertTrue(director.install(*self.args,apply=True)['changed'])
