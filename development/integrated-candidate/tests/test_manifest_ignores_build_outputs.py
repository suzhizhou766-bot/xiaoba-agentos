import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
SCRIPT = ROOT / "scripts/create_manifest.py"


def load_manifest_module():
    spec = importlib.util.spec_from_file_location("create_manifest_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _manifest_repo_paths(module) -> list[str]:
    manifest = json.loads((ROOT / module.MANIFEST_NAME).read_text(encoding="utf-8"))
    dir_map = {dst_rel + "/": src.relative_to(REPO).as_posix() + "/" for src, dst_rel in module.projected_sources(ROOT)}
    file_map = {dst_rel: src.relative_to(REPO).as_posix() for src, dst_rel in module.projected_files(ROOT)}
    repo_paths: list[str] = []
    for key in sorted(manifest["files"]):
        if key in file_map:
            repo_paths.append(file_map[key])
            continue
        matched = next((dst + key[len(pref):] for pref, dst in dir_map.items() if key.startswith(pref)), None)
        repo_paths.append(matched if matched is not None else f"development/integrated-candidate/{key}")
    return repo_paths


class ManifestBuildOutputTest(unittest.TestCase):
    def test_director_build_outputs_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "src"
            director = root / "xiaoba_monitor_shared" / "小八3D导演台"
            (director / "dist").mkdir(parents=True)
            (director / "src" / "dist").mkdir(parents=True)
            (director / "src-tauri" / "target").mkdir(parents=True)
            (director / "dist" / "x.js").write_text("generated")
            (director / "a.tsbuildinfo").write_text("generated")
            (director / "src" / "x.ts").write_text("source")
            (director / "src" / "dist" / "helper.ts").write_text("nested source")
            (director / "src-tauri" / "target" / "build.o").write_text("generated")

            module = load_manifest_module()
            found = {path.relative_to(root).as_posix() for path in module._walk_regular_files(root)}

            self.assertNotIn("xiaoba_monitor_shared/小八3D导演台/dist/x.js", found)
            self.assertNotIn("xiaoba_monitor_shared/小八3D导演台/a.tsbuildinfo", found)
            self.assertNotIn("xiaoba_monitor_shared/小八3D导演台/src-tauri/target/build.o", found)
            self.assertIn("xiaoba_monitor_shared/小八3D导演台/src/x.ts", found)
            self.assertIn("xiaoba_monitor_shared/小八3D导演台/src/dist/helper.ts", found)

    def test_manifest_files_are_never_git_ignored(self):
        if not (REPO / ".git").exists():
            self.skipTest("requires git working tree")
        module = load_manifest_module()
        repo_paths = _manifest_repo_paths(module)
        proc = subprocess.run(
            ["git", "-C", str(REPO), "check-ignore", "-z", "--stdin"],
            input=("\0".join(repo_paths) + "\0").encode("utf-8"),
            capture_output=True,
        )
        ignored = [item.decode("utf-8") for item in proc.stdout.split(b"\0") if item]
        self.assertEqual([], ignored, f"manifest entries must not be ignored by git: {ignored}")

    def test_director_gitignore_dist_rule_is_anchored_to_build_root(self):
        if not (REPO / ".git").exists():
            self.skipTest("requires git working tree")
        probes = [
            "monitor/小八3D导演台/dist/index.html",
            "monitor/小八3D导演台/node_modules/pkg/index.js",
            "monitor/小八3D导演台/src-tauri/target/debug/app",
            "monitor/小八3D导演台/src/dist/helper.ts",
            "monitor/小八3D导演台/sub/node_modules/a.js",
        ]
        proc = subprocess.run(
            ["git", "-C", str(REPO), "check-ignore", "-z", "--stdin"],
            input=("\0".join(probes) + "\0").encode("utf-8"),
            capture_output=True,
        )
        ignored = {item.decode("utf-8") for item in proc.stdout.split(b"\0") if item}
        self.assertEqual(
            {
                "monitor/小八3D导演台/dist/index.html",
                "monitor/小八3D导演台/node_modules/pkg/index.js",
                "monitor/小八3D导演台/src-tauri/target/debug/app",
            },
            ignored,
        )


if __name__ == "__main__":
    unittest.main()
