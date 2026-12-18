"""Isolated fixture only. These terminal and product placeholders are not user decisions."""
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from xiaoba_agentos import creative_track as ft
from xiaoba_agentos import delivery, experience_loop
from xiaoba_agentos.store import EventStore


class Tty(io.StringIO):
    def isatty(self):
        return True


class CreativeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.v = self.root/"Vault"
        (self.v/ft.BASE).mkdir(parents=True)
        (self.v/"root.md").write_text('---\nid: root\nstatus: active\n---\n- [[70_复利规则/经验索引]]\n')
        (self.v/"70_复利规则/经验索引.md").write_text(
            '---\nid: experiences\nstatus: active\nparent: root\n---\n# 经验\n')
        self.play = self.root/"Playbook/打法"
        self.play.mkdir(parents=True)
        self.graph = self.root/"graph"
        self.graph.mkdir()
        self.db = EventStore(self.root/"run/local.sqlite3")
        self.db.initialize()
        self.cfg = SimpleNamespace(
            memory=dict(obsidian_vault=str(self.v),knowlp_vault=str(self.v),
                        knowlp_graph_dir=str(self.graph),knowlp_enabled=True),
            runtime_dir=self.root/"run", project_dir=Path(ft.__file__).resolve().parents[2])
        self.a = ft.CreativeTrack(self.cfg, self.db)
        self.a.bridge._rebuild_and_verify_index(self.v)
        self.mock = patch.object(ft,"FAST_POLICY_RELEASED",True)
        self.mock.start()
        self.addCleanup(self.mock.stop)
        self.req = self.make("first","降低灯光反差，保留人像肤色过渡。")

    def file(self, name, value):
        f = self.root/name
        f.write_text(value)
        return dict(path=str(f),sha256=ft.sha(f.read_bytes()))

    def delivery(self, task, action):
        detail = self.detail(task)
        value = dict(origin="user",user_message="交付" if action=="accept" else "撤回验收",
                     message_id="test-message-"+task+action,source_ref="TEST-fixture",
                     real_task_id=task,real_task=detail["real_task"],artifact=detail["artifact"],
                     delivery_record=self.file("TEST-"+task+action+".txt","TEST only"),
                     expected=detail["expected"],decision=action)
        authority = delivery.user_decision(value,channel="cli_user_declaration",explicit=True)
        experience_loop.record_delivery(self.db,value,authority=authority)

    def detail(self, task):
        with self.db.read_only() as db:
            return delivery.detail_tx(db,task)

    def make(self, task, claim, accepted=True):
        artifact = dict(self.file(task+".png","TEST fixture "+task),version="v1")
        claims = [dict(claim=claim,**{"class":"artifact"})]
        app = self.file("creative-use-"+task+".json",json.dumps(dict(
            task=task,artifact_sha256=artifact["sha256"],artifact_version="v1",
            claims_sha256=ft.digest(claims),steps="先调整面光，再校正肤色。",scope="首镜头"),ensure_ascii=False))
        real = dict(id=task,workspace=str(self.root),authorization_ref="TEST",
                    description="调色练习，压低反光。",task_type="调色",creative_kind="creative",
                    creative_use_sha256=app["sha256"])
        delivery.register_direct(self.db,dict(version=1,real_task=real,artifact=artifact,
            result=self.file(task+".txt","TEST 完成一项调色练习，留下灯光过渡。")))
        if accepted:
            self.delivery(task,"accept")
        return dict(action="new",note=None,base=None,draft=dict(
            task=task,kind="creative",title="人像灯光调色",claims=claims,application=app))

    def decide(self, req=None):
        with patch.object(ft.CreativeTrack,"_ask",return_value=None):
            return self.a.decide(req or self.req)

    def test_disabled_and_no_noninteractive_approval(self):
        with patch.object(ft,"FAST_POLICY_RELEASED",False):
            with self.assertRaises(ValueError): self.decide()
        with patch.object(sys,"stdin",io.StringIO("yes\n")):
            with self.assertRaises(ValueError): self.a.decide(self.req)

    def test_command_must_match_confirmation(self):
        plan={"action":"new"}
        for val,expected in (("",False),("yes",False),
                             ("本人确认 undo "+ft.digest(plan)[:12]+" TEST",False),
                             ("本人确认 new "+ft.digest(plan)[:12]+" TEST",True)):
            with patch.object(sys,"stdin",Tty(val+"\n")),patch.object(sys,"stderr",Tty()),\
                    patch.object(ft.secrets,"token_hex",return_value="TEST"):
                if expected: self.a._ask(plan)
                else:
                    with self.assertRaises(ValueError):self.a._ask(plan)

    def test_strict_audit_mixed_injection(self):
        item=self.req["draft"]
        for kind in ("system_rule","audit","code_method","mixed","unknown"):
            with self.assertRaises(ValueError):ft.draft(dict(item,kind=kind))
        for s in ("运行 python 脚本调色","执行命令调色","修改 系 统 规则优化画面",
                  "[[旁路链接]]调色","更换配置后调色","音效 ＳＵＤＯ 改动","普通无关内容"):
            with self.subTest(text=s),self.assertRaises(ValueError):
                ft.draft(dict(item,claims=[{"class":"artifact","claim":s}]))
        with self.assertRaises(ValueError):
            ft.draft(dict(item,claims=item["claims"]+[{"class":"code","claim":"画面"}]))
        with self.assertRaises(ValueError):self.decide(dict(self.req,approved=True))

    def test_invalid_delivery(self):
        second=self.make("pending","保留肤色。",False)
        with self.assertRaises(ValueError):self.decide(second)
        self.delivery("first","withdraw")
        with self.assertRaises(ValueError):self.decide()

    def test_changed_product_or_evidence(self):
        self.file("first.png","changed")
        with self.assertRaises(ValueError):self.decide()
        other=self.make("second","保留肤色。")
        self.file("creative-use-second.json","{}")
        with self.assertRaises(ValueError):self.decide(other)

    def test_untrusted_claim_rewrite(self):
        self.req["draft"]["claims"][0]["claim"]="改善肤色。"
        with self.assertRaises(ValueError):self.decide()

    def test_task_reuse_migration_forbidden(self):
        old=self.req["draft"]
        forged=dict(old,task="not-registered")
        with self.assertRaises(ValueError):self.decide(dict(self.req,draft=forged))

    def test_top_three_server_computed_and_bound(self):
        for i in range(5):(self.play/f"{i}.md").write_text("肤色过渡调色灯光"+str(i))
        def race(plan):
            self.assertEqual(len(plan["top3"]),3)
            self.assertTrue(all(x["source"]=="实战打法" for x in plan["top3"]))
            (self.play/"4.md").write_text("变化了")
        with patch.object(self.a,"_ask",side_effect=race):
            with self.assertRaises(ValueError):self.a.decide(self.req)
        self.assertFalse(self.a.search("肤色")["authoritative"])

    def test_publish_replay_old_reader_and_revert(self):
        receipt=self.decide()
        self.assertTrue(self.db.verify_event_chain()["ok"])
        self.assertEqual(receipt["outcome"],ft.EVENTS[1])
        got=self.a.search("肤色")["hits"]
        self.assertEqual([h["source"] for h in got],["正式经验"])
        f=self.a.bridge._verified_source(got[0])
        self.assertTrue(ft.active_fast_source(self.db,f))
        self.assertTrue(self.a.bridge._database_active(f))
        self.assertIsNone(self.db.get_memory_candidate(receipt["note"]))
        with patch.object(ft,"FAST_POLICY_RELEASED",False):
            self.assertFalse(self.a.bridge._database_active(f))
        with self.assertRaises(ValueError):self.decide()
        with self.assertRaises(ValueError):self.a.resume(receipt["operation"])
        self.decide(dict(action="undo",note=receipt["note"],base=receipt["operation"],draft=None))
        self.assertFalse(self.a.search("肤色")["hits"])
        self.assertFalse(ft.active_fast_source(self.db,f))
        self.assertNotIn(ft.note_path(receipt["note"]), (self.graph/"meta_index.json").read_text())
        with self.db.read_only() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory_reviews").fetchone()[0],0)

    def test_undo_old_cannot_destroy_new_revision(self):
        first=self.decide()
        n=first["note"]
        second=self.decide(dict(self.make("b","肤色过渡保留眼睛高光。"),action="merge",note=n,base=first["operation"]))
        third=self.decide(dict(self.make("c","肤色过渡保留衣物质感。"),action="merge",note=n,base=second["operation"]))
        with self.assertRaises(ValueError):
            self.decide(dict(action="undo",note=n,base=second["operation"],draft=None))
        self.assertIn("衣物",self.a._note(n).read_text())
        self.decide(dict(action="undo",note=n,base=third["operation"],draft=None))
        self.assertNotIn("衣物",self.a._note(n).read_text())
        self.assertIn("眼睛",self.a._note(n).read_text())

    def interrupt(self):
        with patch.object(self.a.bridge,"_rebuild_and_verify_index",side_effect=OSError("TEST")):
            with self.assertRaises(OSError):self.decide()
        with self.db.read_only() as db:
            pending=ft.timeline(db)[2]
        self.a=ft.CreativeTrack(self.cfg,self.db)
        with self.assertRaises(ValueError):self.a.search("肤色")
        return pending

    def test_recover_after_index_interruption(self):
        p=self.interrupt()
        self.assertEqual(self.a.status()["pending"]["operation"],p["operation"])
        self.a.resume(p["operation"])
        self.assertIsNone(self.a.status()["pending"])
        self.assertTrue(self.a.search("肤色")["hits"])

    def test_interrupted_recovery_stale_acceptance(self):
        p=self.interrupt()
        self.delivery("first","withdraw")
        self.assertEqual(self.a.resume(p["operation"])["outcome"],ft.EVENTS[3])
        self.assertFalse(self.a.search("肤色")["hits"])

    def test_interruption_third_party_edits_preserved(self):
        p=self.interrupt()
        note=self.a._note(p["note"])
        note.write_text("其他人编辑")
        with self.assertRaises(ValueError):self.a.resume(p["operation"])
        self.assertEqual(note.read_text(),"其他人编辑")

    def test_changed_title_cannot_republish_same_delivery(self):
        self.decide()
        self.req["draft"]["title"]="另一个调色标题"
        with self.assertRaises(ValueError): self.decide()

    def test_all_dirty_files_are_reverified_if_recovery_interrupted(self):
        p=self.interrupt()
        self.delivery("first","withdraw")
        with patch.object(self.a.bridge,"_rebuild_and_verify_index",side_effect=OSError("test")):
            with self.assertRaises(OSError):self.a.resume(p["operation"])
        self.assertEqual(self.a.resume(p["operation"])["outcome"],ft.EVENTS[3])
        self.assertFalse(self.a.search("肤色")["hits"])

    def test_no_forged_public_events(self):
        for kind in (*ft.EVENTS,"memory.fast_track_basis"):
            with self.assertRaises(ValueError): self.db.append_event(None,kind,{})

    def test_static_navigation_does_not_rewrite_when_counts_change(self):
        from xiaoba_agentos.review_ui_assets.server import Center
        import threading
        center=Center.__new__(Center)
        center.root=self.root
        (self.root/".runtime").mkdir()
        center.runtime=self.root/"run"
        center.lock=threading.RLock()
        center.db=self.db.path
        center.last_fingerprint=None
        center.sync_status={}
        center.vault=self.v
        center.graph=self.graph
        # The queue belongs to learning, not to the experience catalog.
        (self.v/"root.md").write_text('---\nid: root\nstatus: active\n---\n- [[70_复利规则]]\n')
        (self.v/"70_复利规则.md").write_text(
            '---\nid: learning\nparent: root\nstatus: active\n---\n- [[70_复利规则/经验索引]]\n')
        self.a.catalog.write_text(self.a.catalog.read_text().replace("parent: root","parent: learning"))
        center.verify=lambda:{"release_dir":str(self.cfg.project_dir.parent)}
        center.workflow_views=lambda:{}
        center.snapshot=lambda:([],[],0,[])
        # The synthetic site supplies the existing read-only index builder only.
        original=ft.sys.modules[Center.__module__].subprocess.run
        def invoke(args,**kwargs):
            if str(args[1]).endswith("/agentos/scripts/build_knowlp_index.py"):
                args=[args[0],str(self.cfg.project_dir/"scripts/build_knowlp_index.py"),*args[2:]]
            return original(args,**kwargs)
        with patch("subprocess.run",side_effect=invoke):
            center.sync()
            self.assertTrue(center.sync_status["ok"],center.sync_status)
            note=self.v/"70_复利规则/待审队列.md"
            identity=note.stat().st_ino, note.stat().st_mtime_ns
            self.assertEqual(note.read_text().count("http://127.0.0.1:8799/#review"),1)
            self.assertLess(note.stat().st_size,512)
            center.snapshot=lambda:([dict(task_id="private-fixture",status="delivery_approved",
                                          evidence_sha256="a"*64,updated_at=99)],[],1,[])
            center.sync(force=True)
            self.assertTrue(center.sync_status["ok"],center.sync_status)
            self.assertEqual(center.sync_status["pending"],1)
            self.assertEqual(identity,(note.stat().st_ino,note.stat().st_mtime_ns))
            self.assertNotIn("private-fixture",note.read_text())
            self.assertEqual((self.v/"70_复利规则.md").read_text().count("[[70_复利规则/待审队列]]"),1)

    def test_cli_dispatch_and_default_compatibility(self):
        from xiaoba_agentos import cli
        from xiaoba_agentos.cli_groups.memory_ops import dispatch_memory_and_review
        import contextlib
        parser=cli.build_parser()
        self.assertFalse(parser.parse_args(["memory-retrieve","背景光"]).business)
        args=parser.parse_args(["memory-retrieve","灯光","--business","--json"])
        (self.play/"调色.md").write_text("灯光照到肤色")
        self.decide()
        output=io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(dispatch_memory_and_review(cli,self.cfg,self.db,args),0)
        self.assertEqual({h["source"] for h in json.loads(output.getvalue())["hits"]},{"正式经验","实战打法"})
        for arg in (["memory-fast-review"],["memory-fast-undo","note","revision"],["memory-fast-resume","op"]):
            with patch.object(ft,"FAST_POLICY_RELEASED",False),contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(dispatch_memory_and_review(cli,self.cfg,self.db,parser.parse_args(arg)),1)

    def test_chain_corruption_and_scope_escape(self):
        (self.play/"bad.md").symlink_to(self.v/"root.md")
        with self.assertRaises(ValueError):self.a.search("人像")
        with self.db.connect() as db:
            db.execute("UPDATE events SET event_hash='TEST' WHERE sequence=1")
        with self.assertRaises((RuntimeError,ValueError)):self.decide()

    # New tests use only temporary synthetic tasks. No real acceptance or switch.
    def test_business_skips_nonactive_and_governance_playbook(self):
        for i, header in enumerate(("status: pending", "status: withdrawn",
                                    'status: "retired"', "status: active\nauthority: true",
                                    "status: active\ntype: governance",
                                    "status: retired\nstatus: active", "status: draft")):
            (self.play/f"{i}.md").write_text("---\n"+header+"\n---\n灯光")
        (self.play/"待审队列.md").write_text("灯光")
        (self.play/"治理规则.md").write_text("灯光")
        (self.play/"有效.md").write_text("---\nstatus: active\nauthority: false\n---\n灯光")
        (self.play/"历史无头打法.md").write_text("灯光")
        got = self.a.search("灯光")["hits"]
        self.assertEqual({Path(row["path"]).name for row in got}, {"有效.md","历史无头打法.md"})
        self.assertTrue(all(not x["authority"] and x["source"] == "实战打法" for x in got))

    def test_mixed_cannot_be_relabelled_as_visual(self):
        for claim in ("AE 自动化批量调色", "提升权限后保留肤色", "AE 表达式控制灯光",
                      "修改数据库表并补光", "使用 ExtendScript 控制灯光",
                      "提高画面亮度后运行 JSX", "摄影画面使用 shellcode"):
            with self.subTest(claim=claim), self.assertRaises(ValueError):
                ft.draft(dict(self.req["draft"], claims=[{"class":"artifact","claim":claim}]))
        for claim in ("字幕保留负空间", "AE 视觉动效保持颗粒感", "音频降低齿音"):
            self.assertEqual(ft.draft(dict(self.req["draft"],
                claims=[{"class":"artifact","claim":claim}]))["claims"][0]["claim"], claim)

    def test_published_withdrawal_closes_both_readers(self):
        receipt = self.decide()
        old = self.a.bridge._verified_source(self.a.search("肤色")["hits"][0])
        self.delivery("first","withdraw")
        self.assertFalse(self.a.bridge._database_active(old))
        self.assertFalse(self.a.search("肤色")["hits"])
        self.assertFalse(self.a.status()["active"])
        self.assertEqual(self.a.status()["quarantined"][0]["note"],receipt["note"])
        # Retire is still possible: it is not republication.
        self.decide(dict(action="undo",note=receipt["note"],base=receipt["operation"],draft=None))
        self.assertFalse(self.a.status()["quarantined"])

    def test_stale_ancestor_blocks_merge_and_restore(self):
        first = self.decide()
        n = first["note"]
        second = self.decide(dict(self.make("b","肤色过渡保留眼睛高光。"),
                                  action="merge",note=n,base=first["operation"]))
        self.delivery("first","withdraw")
        self.assertFalse(self.a.search("肤色")["hits"])
        with self.assertRaises(ValueError):
            self.decide(dict(self.make("c","肤色保留衣物质感。"),
                             action="merge",note=n,base=second["operation"]))
        with self.assertRaises(ValueError):
            self.decide(dict(action="undo",note=n,base=second["operation"],draft=None))

    def test_undo_cannot_span_aba_during_confirmation(self):
        first = self.decide()
        n = first["note"]
        undo = dict(action="undo",note=n,base=first["operation"],draft=None)
        def changed_then_restored(_):
            second = self.decide(dict(self.make("b","肤色过渡保留眼睛高光。"),
                                      action="merge",note=n,base=first["operation"]))
            self.decide(dict(undo,base=second["operation"]))
        with patch.object(self.a,"_ask",side_effect=lambda p: changed_then_restored(p)
                          if p["base"] == first["operation"] and p["action"] == "undo" else None):
            with self.assertRaises(ValueError):
                self.a.decide(undo)
        self.assertEqual(self.a.status()["active"][0]["revision"],first["operation"])

    def test_evidence_drift_during_index_stays_recoverable(self):
        rebuild = self.a.bridge._rebuild_and_verify_index
        def race(vault):
            result = rebuild(vault)
            (self.root/"creative-use-first.json").write_text("{}")
            return result
        with patch.object(self.a.bridge,"_rebuild_and_verify_index",side_effect=race):
            with self.assertRaises(ValueError):
                self.decide()
        pending = self.a.status()["pending"]
        self.assertEqual(self.a.resume(pending["operation"])["outcome"],ft.EVENTS[3])
        self.assertFalse(self.a.search("肤色")["hits"])

    def test_readonly_preview_with_policy_off_does_not_backfill(self):
        from xiaoba_agentos import cli
        from xiaoba_agentos.cli_groups.memory_ops import dispatch_memory_and_review
        import contextlib
        with patch.object(ft,"FAST_POLICY_RELEASED", False):
            data = self.make("off","逆光画面保留肤色。")["draft"]
            del data["application"]
            (self.play/"光.md").write_text("逆光画面保留肤色")
            with self.db.read_only() as db:
                before = db.execute("SELECT count(*) FROM events").fetchone()[0]
            args = cli.build_parser().parse_args(["memory-fast-preview","--json"])
            out = io.StringIO()
            with contextlib.redirect_stdout(out), patch.object(sys,"stdin",io.StringIO(json.dumps(data)+"\n")):
                self.assertEqual(dispatch_memory_and_review(cli,self.cfg,self.db,args),0)
            result = json.loads(out.getvalue())
            self.assertFalse(result["basis_bound"])
            self.assertTrue(result["read_only"])
            self.assertFalse(result["authorized"])
            self.assertEqual(result["top3"][0]["source"],"实战打法")
            self.assertNotIn(str(self.root),out.getvalue())
            with self.db.read_only() as db:
                self.assertEqual(before,db.execute("SELECT count(*) FROM events").fetchone()[0])
        # A preview does not retroactively issue authority when the policy changes.
        with self.assertRaises(ValueError):
            self.decide(dict(self.req,draft=data))

    def test_preview_uses_frozen_reference_only(self):
        data = dict(self.req["draft"])
        app = data.pop("application")
        preview = self.a.preview(data)
        self.assertTrue(preview["basis_bound"])
        self.assertEqual(preview["evidence"]["application_sha256"],app["sha256"])
        self.assertEqual(preview["choices"],["new","abandon"])
        self.assertFalse(preview["authorized"])
        self.assertEqual(self.decide(dict(self.req,draft=data))["outcome"],ft.EVENTS[1])
        with self.assertRaises(ValueError):
            self.a.preview(data)
        other = self.make("unrelated","灯光降低反差。")["draft"]
        del other["application"]
        (self.root/"creative-use-unrelated.json").write_text("{}")
        with self.assertRaises(ValueError):
            self.a.preview(other)

    def test_previously_approved_candidate_cannot_migrate(self):
        with self.db.connect() as db:
            db.execute("INSERT INTO tasks(id,prompt,status,max_attempts,run_after,created_at,updated_at) "
                       "VALUES ('first','TEST','completed',1,0,0,0)")
            db.execute("INSERT INTO memory_candidates(task_id,status,staged_path,evidence_sha256,created_at,updated_at) "
                       "VALUES (?,?,'test',?,0,0)", ("first","delivery_approved","a"*64))
        with self.assertRaises(ValueError):
            self.a.preview(self.req["draft"])
        with self.assertRaises(ValueError):
            self.decide()
        self.assertEqual(self.db.get_memory_candidate("first")["status"],"delivery_approved")

    # --- 阻断1：无效历史定位符隔离（合成反例，仅用临时库/临时 Vault） ---

    def published(self, task, locator):
        """Insert a published experience row with a caller-supplied locator.

        The row is the only thing under test: the locator is whatever history
        left behind (NULL, blank, another directory, outside the vault, ...).
        ``memory_candidates.task_id`` carries a foreign key in the formal test
        database, so the synthetic task row goes in first, in the same
        transaction. Foreign keys stay enforced.
        """
        with self.db.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO tasks(id,prompt,status,max_attempts,run_after,"
                       "created_at,updated_at) VALUES (?,'TEST','completed',1,0,0,0)", (task,))
            db.execute("INSERT INTO memory_candidates(task_id,status,staged_path,published_path,"
                       "evidence_sha256,created_at,updated_at) VALUES (?,'published','test',?,?,0,0)",
                       (task, locator, "b" * 64))

    def drop_candidate(self, task):
        with self.db.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM memory_candidates WHERE task_id=?", (task,))

    def events(self):
        with self.db.read_only() as db:
            return db.execute("SELECT count(*) FROM events").fetchone()[0]

    def notes(self):
        return sorted(p.name for p in (self.v / ft.BASE).glob("*.md"))

    def test_locator_reasons_are_classified_without_echo(self):
        """The classifier returns a code, never the stored string."""
        vault = self.v
        outside = self.root / ".." / "SECRET-NOT-IN-VAULT" / "经验" / "创作修订-x.md"
        escaping = "../" + "SECRET-ESCAPE/经验/创作修订-x.md"
        good = ft.note_path("11111111-1111-1111-1111-111111111111")
        cases = [(None, "null_path"), ("", "empty_path"), ("   ", "empty_path"),
                 (17, "invalid_type"), (str(outside), "outside_vault"),
                 (escaping, "escaping_path"),
                 ("Playbook/打法/历史.md", "non_experience_dir"),
                 (str(vault / "70_复利规则/经验索引.md"), "non_experience_dir")]
        for value, expected in cases:
            with self.subTest(value=repr(value)[:40]):
                rel, reason = self.a.locator(value)
                self.assertIsNone(rel)
                self.assertEqual(reason, expected)
        self.assertEqual(self.a.locator(good), (good, None))
        self.assertNotIn("SECRET", repr(self.a.locator(str(outside))))

    def test_bad_locators_only_add_skips_and_keep_ranking(self):
        (self.play/"调色.md").write_text("肤色过渡与灯光反差")
        healthy = self.a.search("肤色")
        self.assertTrue(healthy["corpus_complete"])
        self.assertFalse(healthy["partial"])
        self.assertEqual(healthy["skipped"], 0)
        self.assertEqual(healthy["skip_reasons"], {})
        secret = "SECRET-NOT-IN-VAULT"
        self.published("null-locator", None)
        self.published("blank-locator", "")
        self.published("other-dir", "Playbook/打法/历史.md")
        self.published("outside", str(self.root / ".." / secret / "经验" / "创作修订-x.md"))
        self.published("escaping", "../" + secret + "/经验/创作修订-x.md")
        got = self.a.search("肤色")
        # Ordinary retrieval is untouched: same hits, same order, same corpus hash.
        self.assertEqual(got["hits"], healthy["hits"])
        self.assertEqual(got["corpus_sha256"], healthy["corpus_sha256"])
        self.assertEqual([h["source"] for h in got["hits"]], ["实战打法"])
        # Observability: counts and reason codes, and no locator text anywhere.
        self.assertEqual(got["skipped"], 5)
        self.assertEqual(got["skip_reasons"], {"null_path": 1, "empty_path": 1,
                                               "non_experience_dir": 1, "outside_vault": 1,
                                               "escaping_path": 1})
        self.assertFalse(got["corpus_complete"])
        self.assertFalse(got["dedupe_complete"])
        self.assertTrue(got["partial"])
        self.assertNotIn("approvable", got)  # 审批资格不由查重完整性推导
        self.assertEqual(len(got["skip_hints"]), len(got["skip_reasons"]))
        dumped = json.dumps(got, ensure_ascii=False)
        self.assertNotIn(secret, dumped)
        self.assertNotIn(str(self.root), dumped)

    def test_preview_stays_healthy_with_one_empty_locator(self):
        """健康打法 + 一条空路径：预览仍只读、未授权、有命中、无写入。"""
        (self.play/"光.md").write_text("逆光画面保留肤色过渡")
        self.published("empty-locator", "")
        before = self.events()
        result = self.a.preview(self.req["draft"])
        self.assertTrue(result["read_only"])
        self.assertFalse(result["authorized"])
        self.assertFalse(result["enabled"] is None)
        self.assertEqual(result["top3"][0]["source"], "实战打法")
        self.assertEqual(result["top3"][0]["path"], "Playbook/打法/光.md")
        self.assertEqual(result["skip_reasons"], {"empty_path": 1})
        self.assertEqual(result["skipped"], 1)
        self.assertFalse(result["corpus_complete"])
        self.assertNotIn("approvable", result)  # 预览没有审批资格，也不由完整性推导
        # 不完整查重不提示可新建、可合并：只有放弃，健康预览仍按旧形状。
        self.assertEqual(result["choices"], ["abandon"])
        self.assertFalse([h for h in result["top3"] if h["mergeable"]])
        # Read-only really is read-only.
        self.assertEqual(self.events(), before)
        self.assertEqual(self.notes(), [])
        self.assertNotIn(str(self.root), json.dumps(result, ensure_ascii=False))

    def test_business_cli_search_survives_broken_locator(self):
        from xiaoba_agentos import cli
        from xiaoba_agentos.cli_groups.memory_ops import dispatch_memory_and_review
        import contextlib
        (self.play/"调色.md").write_text("灯光照到肤色")
        secret = "SECRET-NOT-IN-VAULT"
        self.published("outside", str(self.root / ".." / secret / "经验" / "创作修订-x.md"))
        out = io.StringIO()
        args = cli.build_parser().parse_args(["memory-retrieve", "灯光", "--business", "--json"])
        with contextlib.redirect_stdout(out):
            self.assertEqual(dispatch_memory_and_review(cli, self.cfg, self.db, args), 0)
        printed = out.getvalue()
        result = json.loads(printed)
        self.assertEqual({h["source"] for h in result["hits"]}, {"实战打法"})
        self.assertTrue(result["hits"])
        self.assertFalse(result["authoritative"])
        self.assertEqual(result["skip_reasons"], {"outside_vault": 1})
        self.assertFalse(result["corpus_complete"])
        self.assertNotIn(secret, printed)
        self.assertNotIn(str(self.root), printed)

    def test_partial_dedupe_cannot_be_approved_or_written(self):
        (self.play/"肤色.md").write_text("肤色过渡的灯光做法")
        self.published("blank", "   ")
        events, notes = self.events(), self.notes()
        with self.assertRaises(ValueError) as caught:
            self.decide()
        self.assertIn("不完整", str(caught.exception))
        self.assertNotIn("SECRET", str(caught.exception))
        self.assertEqual(self.events(), events)
        self.assertEqual(self.notes(), notes)
        self.assertFalse(self.a.status()["active"])
        # Control: the very same request approves once the corpus is complete.
        self.drop_candidate("blank")
        self.assertEqual(self.decide()["outcome"], ft.EVENTS[1])
        after = self.a.search("肤色")
        self.assertTrue(after["corpus_complete"])
        self.assertEqual(after["skipped"], 0)
        self.assertEqual({h["source"] for h in after["hits"]}, {"实战打法", "正式经验"})

    def test_missing_optional_playbook_keeps_experiences_with_notice(self):
        import shutil
        self.decide()
        healthy = self.a.search("肤色")
        self.assertTrue(healthy["corpus_complete"])
        self.assertEqual([h["source"] for h in healthy["hits"]], ["正式经验"])
        shutil.rmtree(self.play)
        got = self.a.search("肤色")
        # The published experience survives; the missing optional source is a notice.
        self.assertEqual([h["source"] for h in got["hits"]], ["正式经验"])
        self.assertEqual(got["corpus_sha256"], healthy["corpus_sha256"])
        self.assertEqual(got["skip_reasons"], {"playbook_missing": 1})
        self.assertIn("实战打法", " ".join(got["skip_hints"]))
        self.assertFalse(got["corpus_complete"])
        self.assertNotIn("approvable", got)  # 审批资格不由查重完整性推导
        second = self.make("second", "肤色过渡保留眼神光。")
        events = self.events()
        with self.assertRaises(ValueError) as caught:
            self.decide(second)
        self.assertIn("不完整", str(caught.exception))
        self.assertEqual(self.events(), events)
        self.play.mkdir(parents=True)
        self.assertTrue(self.a.search("肤色")["corpus_complete"])
        self.assertEqual(self.decide(second)["outcome"], ft.EVENTS[1])

    def test_integrity_and_symlink_failures_stay_refused(self):
        import shutil
        (self.play/"有效.md").write_text("灯光肤色")
        # A published note that is not in the generated index is still index damage.
        ghost = self.v / ft.BASE / "创作修订-11111111-1111-1111-1111-111111111111.md"
        ghost.write_text('---\nid: "experience-x"\nstatus: "active"\nauthority: false\n'
                         'source_task_id: "11111111-1111-1111-1111-111111111111"\n---\n\n# 光\n')
        self.published("ghost", str(ghost.relative_to(self.v)))
        with self.assertRaises(ValueError):
            self.a.search("灯光")
        self.drop_candidate("ghost")
        # A symlinked file inside the optional source keeps failing closed.
        (self.play/"link.md").symlink_to(self.v / "root.md")
        with self.assertRaises(ValueError):
            self.a.search("灯光")
        (self.play/"link.md").unlink()
        # So does a symlinked playbook root.
        real = self.root / "playbook-real"
        real.mkdir()
        (real/"a.md").write_text("灯光肤色")
        shutil.rmtree(self.play)
        self.play.symlink_to(real)
        with self.assertRaises(ValueError):
            self.a.search("灯光")
        self.play.unlink()
        self.play.mkdir()
        # Duplicated index rows and a missing index are not skipped either.
        meta = self.graph / "meta_index.json"
        rows = json.loads(meta.read_text())
        meta.write_text(json.dumps(rows + [rows[0]], ensure_ascii=False))
        with self.assertRaises(ValueError):
            self.a.search("灯光")
        meta.unlink()
        with self.assertRaises(ValueError):
            self.a.search("灯光")

    def test_dangling_playbook_link_is_not_reported_as_missing(self):
        """打法 自身是指向不存在目标的软链：可疑路径，不是“可选目录缺失”。"""
        import shutil
        (self.play/"有效.md").write_text("灯光肤色")
        shutil.rmtree(self.play)
        self.play.symlink_to(self.root / "SECRET-GONE-TARGET" / "打法")
        events = self.events()
        with self.assertRaises(ValueError):
            self.a.search("灯光")
        self.assertEqual(self.events(), events)
        # 换回真实目录后仍是健康集合：缺失与坏链接不是一回事。
        self.play.unlink()
        self.play.mkdir()
        healthy = self.a.search("灯光")
        self.assertTrue(healthy["corpus_complete"])
        self.assertEqual(healthy["skip_reasons"], {})

    def test_dangling_parent_playbook_link_is_not_reported_as_missing(self):
        """父层 Playbook 指向不存在目标：读不到 打法，但这是坏链接而非缺失。"""
        import shutil
        parent = self.root / "Playbook"
        shutil.rmtree(parent)
        parent.symlink_to(self.root / "SECRET-GONE-PARENT")
        self.assertFalse(self.play.exists())
        with self.assertRaises(ValueError):
            self.a.search("灯光")
        parent.unlink()
        self.play.mkdir(parents=True)
        self.assertTrue(self.a.search("灯光")["corpus_complete"])
        # 真正不存在的可选目录才降级为提示。
        self.play.rmdir()
        parent.rmdir()
        got = self.a.search("灯光")
        self.assertEqual(got["skip_reasons"], {"playbook_missing": 1})
        self.assertFalse(got["corpus_complete"])
