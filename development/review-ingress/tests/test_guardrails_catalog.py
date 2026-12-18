"""Offline tests. All publication and Vault inputs are synthetic."""
import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from xiaoba_review import guardrails as catalog


class _Fixture:
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.c, self.v = root / "agentos", root / "vault"
        for key, name in catalog._DOCS.items():
            p = self.v / name
            p.parent.mkdir(exist_ok=True, parents=True)
            phrases = sorted({x[2] for x in catalog._BINDINGS if x[1] == key})
            p.write_text('---\nstatus: "active"\nauthority: true\n---\n# ' + p.stem + '\n' + '\n'.join(phrases))
        markers = {}
        functions = {}
        for i, (_, _, _, item) in enumerate(catalog._BINDINGS, 1):
            rid = "B%02d" % i
            markers[rid] = {"name": rid, "status": "guarded" if i != 7 else "no_automated_test",
                            "tests": ["test_a.py::test_ok"] if i != 7 else []}
            if rid in catalog._PARTIAL:
                markers[rid]["coverage"] = "partial"
            for ref in ((item,) + catalog._RELATED.get(rid, ()) if item else ()):
                path, name = ref.split(":")
                if "/" not in path:
                    path = "src/xiaoba_agentos/" + path + ".py"
                owner, _, func = name.rpartition(".")
                functions.setdefault(path, {}).setdefault(owner, set()).add(func)
        self.markers = {"schema_version": 1, "baselines": markers}
        for path, entries in functions.items():
            p = self.c / path
            p.parent.mkdir(exist_ok=True, parents=True)
            lines = []
            for owner, names in sorted(entries.items()):
                if owner:
                    lines.append("class %s:" % owner)
                for name in sorted(names):
                    if owner == "NodeRuntime":
                        lines.extend(["    def readiness(self, db, source):",
                                      "        return readiness(db, source, self.backends.adapter_for)"])
                    else:
                        lines.append(("    " if owner else "") + "def %s():pass" % name)
            p.write_text("\n".join(lines) + "\n")
        (self.c / "tests").mkdir()
        (self.c / "tests/test_a.py").write_text("def test_ok():pass\n")
        self.bind()

    def bind(self):
        (self.c / "tests/guardrail_marks.json").write_text(json.dumps(self.markers))
        m = self.c / "SOURCE_MANIFEST.json"
        m.write_text(json.dumps(dict(files={f.relative_to(self.c).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
                                           for f in self.c.rglob("*") if f.is_file() and f != m})))
        self.loader = SimpleNamespace(extension=True,rule_sources=(
            self.c, self.v, hashlib.sha256(m.read_bytes()).hexdigest(), "fixture"))


class GuardrailCatalogueTests(_Fixture, unittest.TestCase):
    def test_mapping_is_not_test_result(self):
        status, result = catalog.report(self.loader)
        self.assertEqual(status,200)
        rows = result["rules"]
        self.assertEqual(len(rows),24)
        self.assertTrue(all(r["reference_ok"] and r["last_passed_at"] is None and r["blocks"] is None for r in rows))
        self.assertEqual([r["rule_id"] for r in rows if r["coverage_level"] == "partial"], ["B01","B04","B23","B24"])
        self.assertEqual(rows[6]["coverage_level"],"human_only")
        self.assertIn("用户转交",rows[22]["known_gaps"][0])

    def test_bad_binding_fails_closed(self):
        self.assertEqual(catalog.report(None)[0],503)
        (self.c / "SOURCE_MANIFEST.json").write_text("{}")
        self.assertEqual(catalog.report(self.loader)[0],503)
        self.markers["baselines"].pop("B23")
        self.bind()
        self.assertEqual(catalog.report(self.loader)[0],503)

    def test_inactive_authority_and_drift_are_visible(self):
        f = self.v / catalog._DOCS["记"]
        f.write_text(f.read_text().replace("active","inactive"))
        (self.c / "tests/test_a.py").write_text("def test_changed():pass\n")
        status, result = catalog.report(self.loader)
        self.assertEqual(status,200)
        self.assertIsNone(result["rules"][10]["reference"])
        self.assertFalse(result["rules"][10]["reference_ok"])
        self.assertEqual(result["rules"][10]["invalid_tests"],["test_a.py::test_ok"])
        self.assertTrue(result["rules"][6]["reference_ok"])

    def test_dangling_test_or_external_path(self):
        self.markers["baselines"]["B01"]["tests"] = ["test_a.py::test_other"]
        self.bind()
        self.assertFalse(catalog.report(self.loader)[1]["rules"][0]["reference_ok"])
        self.markers["baselines"]["B01"]["tests"] = ["../test_a.py::test_ok"]
        self.bind()
        self.assertEqual(catalog.report(self.loader)[0],503)


class GuardrailHardeningTests(_Fixture, unittest.TestCase):
    """Negative checks run separately from the original 24-test export replay."""

    def row(self, i):
        status, data = catalog.report(self.loader)
        self.assertEqual(200, status)
        return data["rules"][i - 1]

    def test_b16_exposes_decision_and_exact_entry_not_last_ast_match(self):
        row = self.row(16)
        self.assertTrue(row["reference_ok"])
        self.assertEqual([("readiness", 1), ("NodeRuntime.readiness", 3)],
                         [(loc["function"], loc["line"]) for loc in row["enforcers"]])
        path = self.c / "src/xiaoba_review/node_runtime.py"
        path.write_text(path.read_text().replace("return readiness(", "return other("))
        self.bind()
        self.assertFalse(self.row(16)["reference_ok"])
        self.assertTrue(self.row(15)["reference_ok"])

    def test_class_method_cannot_replace_missing_module_function(self):
        path = self.c / "src/xiaoba_review/node_runtime.py"
        path.write_text(path.read_text().split("\n", 1)[1])
        self.bind()
        self.assertIsNone(self.row(16)["enforcers"][0]["line"])
        self.assertFalse(self.row(16)["reference_ok"])

    def test_anchor_in_body_is_not_authority_metadata(self):
        path = self.v / catalog._DOCS["宪"]
        data = path.read_text()
        for bad in (data.replace("---\n", "", 1),
                    data.replace("authority: true", "authority: true\nauthority: false"),
                    data.replace('status: "active"', 'status: "active"\nstatus: inactive'),
                    data.replace("用户决定目标", "~~~\n用户决定目标\n~~~"),
                    data.replace("用户决定目标", "# 其他章节\n用户决定目标")):
            with self.subTest(source=bad[:45]):
                path.write_text(bad)
                self.assertFalse(self.row(1)["reference_ok"])
                self.assertTrue(self.row(16)["reference_ok"])

    def test_ambiguous_or_nested_test_unresolved_not_passed(self):
        path = self.c / "tests/test_a.py"
        for code in ("def helper():\n    def test_ok(): pass\n",
                     "class A:\n    def test_ok(self): pass\nclass B:\n    def test_ok(self): pass\n"):
            path.write_text(code)
            self.bind()
            row = self.row(3)
            self.assertFalse(row["reference_ok"])
            self.assertEqual({}, row["test_lines"])
            self.assertEqual(["test_a.py::test_ok"], row["invalid_tests"])

    def test_do_not_echo_vault_body_or_synthesize_measurements(self):
        path = self.v / catalog._DOCS["记"]
        path.write_text(path.read_text() + "\nPRIVATE_NOTE_MUST_STAY_LOCAL")
        row = self.row(11)
        self.assertTrue(row["reference_ok"])
        self.assertNotIn("PRIVATE_NOTE", json.dumps(row))
        self.assertEqual({"test_a.py::test_ok": 1}, row["test_lines"])
        for k in ("maintenance_cost", "false_positives", "last_passed_at", "blocks"):
            self.assertIsNone(row[k])

    def test_malformed_marks_fail_closed(self):
        for key, value in (("name", " "), ("untested_rules", "MF-000"), ("tests", {})):
            with self.subTest(key=key):
                self.markers["baselines"]["B01"][key] = value
                self.bind()
                self.assertEqual(503, catalog.report(self.loader)[0])
                self.markers["baselines"]["B01"].update(name="B01", untested_rules=[], tests=["test_a.py::test_ok"])
        self.markers["schema_version"] = True
        self.bind()
        self.assertEqual(503, catalog.report(self.loader)[0])

    def test_duplicate_or_unknown_json_authority_is_not_trusted(self):
        manifest = self.c / "SOURCE_MANIFEST.json"
        manifest.write_text('{"files": {}, ' + manifest.read_text()[1:])
        self.loader.rule_sources = (self.c, self.v, hashlib.sha256(manifest.read_bytes()).hexdigest(), "fixture")
        self.assertEqual(503, catalog.report(self.loader)[0])

    def test_wrong_scope_is_not_interpreted_as_full_coverage(self):
        self.markers["baselines"]["B02"]["coverage"] = "full"
        self.bind()
        row = self.row(2)
        self.assertFalse(row["reference_ok"])
        self.assertEqual("mapped", row["coverage_level"])

    def test_document_symlink_does_not_invalidate_unrelated_rules(self):
        path = self.v / catalog._DOCS["记"]
        local = self.v / "example.md"
        path.rename(local)
        path.symlink_to(local)
        self.assertIsNone(self.row(11)["reference"])
        self.assertTrue(self.row(16)["reference_ok"])
