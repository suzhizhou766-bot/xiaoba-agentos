"""回执原文的重复字段必须先核对，再转为字典。全部使用合成输入。"""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent/'review-ingress'))
from xiaoba_agentos import value_scoring as sc


class RawReceiptCases(unittest.TestCase):
    def example(self, fields):
        return ('{"review_type":"new_experience","score":3,"verdict":"PASS",'
                '"evidence_refs":["task:abc"],"applicability":"仅限同尺寸成品",'
                + fields + '}')

    def test_order_cannot_change_routing(self):
        for key in ('duplicate_of','重复经验','与已有经验重复','DUPLICATE_OF'):
            for a,b in [('X1','无'),('无','X1'),('X1','X2')]:
                with self.subTest(key=key,a=a,b=b):
                    body=self.example(f'"{key}":"{a}","{key}":"{b}"')
                    with self.assertRaises(sc.ConflictingValueReceipt):
                        sc.from_body('r1',body)

    def test_required_receipt_reports_conflict_before_settlement(self):
        with patch.object(sc,'requires_value_receipt',return_value=True):
            for first in ['"X1"','true','[]','"'+('X'*513)+'"']:
                raw=self.example('"duplicate_of":'+first+',"duplicate_of":null')
                self.assertIn("重复经验",sc.value_receipt_problem({'id':'abc'},raw))

    def test_agreeing_values_preserve_optional_and_real_identifiers(self):
        for a,b,expected in [('无',None,None),('  NONE','null',None),(' X1','X1','X1')]:
            body=self.example('"重复经验":'+json.dumps(a)+',"重复经验":'+json.dumps(b))
            self.assertEqual(sc.from_body('r1',body)['duplicate_of'],expected)
        # 字段只属于最外层，证据对象的同名元数据不能影响分流。
        body=self.example('"duplicate_of":"无","extra":{"duplicate_of":"X1","duplicate_of":null}')
        self.assertIsNone(sc.from_body('r1',body)['duplicate_of'])
        self.assertEqual(sc.from_body('r1','评分：3\n重复经验：X1')['duplicate_of'],'X1')

    def test_bytes_aliases_and_unrelated_non_receipt_payload(self):
        spaced = '" duplicate_of ":"X1","与已有经验重复":null'
        with self.assertRaises(sc.ConflictingValueReceipt):
            sc.loads_value_json(self.example(spaced).encode())
        with self.assertRaises(sc.ConflictingValueReceipt):
            sc.loads_value_json(self.example('"重复经验":"ID","duplicate_of":"id"'))
        normal = '{"task_id":"abc","duplicate_of":"X1","duplicate_of":null}'
        self.assertEqual(json.loads(normal), sc.loads_value_json(normal, only_value_receipt=True))
        self.assertEqual([json.loads(normal)],sc.loads_value_json('['+normal+']'))
        with self.assertRaises(sc.ConflictingValueReceipt):
            sc.loads_value_json(self.example('"重复经验":"A","重复经验":"无","nested":{"ignored":1}'))

    def test_host_cli_does_not_submit_contradictory_receipt(self):
        from xiaoba_agentos import cli,host_completion
        from xiaoba_agentos.cli_groups.daily_ops import dispatch_daily_and_tasks
        args=SimpleNamespace(command='task-host-complete',task_id='abc',receipt='fixture',user_chose_host=False)
        raw=self.example('"重复经验":"X1","重复经验":"无"')
        with patch.object(cli,'_print') as out, patch.object(Path,'read_text',return_value=raw), \
                patch.object(host_completion,'complete_host') as complete:
            self.assertEqual(dispatch_daily_and_tasks(cli,None,None,args),1)
            complete.assert_not_called()
            self.assertIn("重复经验",out.call_args.args[0]['error'])
        with patch.object(cli,'_print'), patch.object(Path,'read_text',return_value='{"task_id":"abc"}'), \
                patch.object(host_completion,'complete_host') as complete:
            self.assertEqual(dispatch_daily_and_tasks(cli,None,None,args),0)
            self.assertEqual(complete.call_args.args[3],{'task_id':'abc'})

    def test_stdio_keeps_other_contracts_and_checks_v2(self):
        from xiaoba_review.resource_stdio import JsonStdioResource
        res=JsonStdioResource.__new__(JsonStdioResource)
        res.entry='TEST'
        def start(*args,stdout,**kwargs):
            stdout.write(('{"protocol":"'+res.protocol+'","card_digest":"d",'
                          '"duplicate_of":"X1","duplicate_of":"无"}').encode())
            return SimpleNamespace(communicate=lambda *a,**kw:None,returncode=0)
        with patch.object(res,'resource_identity',return_value={}), \
                patch('xiaoba_review.resource_stdio.subprocess.Popen',side_effect=start):
            with self.assertRaisesRegex(ValueError,'重复经验'):
                res.run({'card_digest':'d','receipt_contract':{'version':2}})
            self.assertEqual('无',res.run({'card_digest':'d'})['duplicate_of'])
