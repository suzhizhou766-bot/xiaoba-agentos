import importlib.util
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/create_manifest.py"


def load_manifest_module():
    spec = importlib.util.spec_from_file_location("create_manifest_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class ManifestBuildOutputTest(unittest.TestCase):
    def test_director_build_outputs_are_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "src"
            director = root / "xiaoba_monitor_shared" / "小八3D导演台"
            (director / "dist").mkdir(parents=True)
            (director / "src").mkdir()
            (director / "src-tauri" / "target").mkdir(parents=True)
            (director / "dist" / "x.js").write_text("generated")
            (director / "a.tsbuildinfo").write_text("generated")
            (director / "src" / "x.ts").write_text("source")
            (director / "src-tauri" / "target" / "build.o").write_text("generated")

            module = load_manifest_module()
            found = {path.relative_to(root).as_posix() for path in module._walk_regular_files(root)}

            self.assertNotIn("xiaoba_monitor_shared/小八3D导演台/dist/x.js", found)
            self.assertNotIn("xiaoba_monitor_shared/小八3D导演台/a.tsbuildinfo", found)
            self.assertNotIn("xiaoba_monitor_shared/小八3D导演台/src-tauri/target/build.o", found)
            self.assertIn("xiaoba_monitor_shared/小八3D导演台/src/x.ts", found)


if __name__ == "__main__":
    unittest.main()
