"""小八动效与视觉图鉴库模块离线测试：用临时目录里的假图鉴文件，不依赖外部目录。"""
import http.client
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from monitor_core import config as cfg, logs  # noqa: E402
from monitor_core.modules.atlas import AtlasModule  # noqa: E402
from monitor_core.web import App, Context  # noqa: E402


class AtlasTests(unittest.TestCase):
    def serve(self, create_index=True, create_catalog=True):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        atlas_dir = root / "atlas"
        if create_index:
            (atlas_dir / "styles").mkdir(parents=True)
            (atlas_dir / "js").mkdir(parents=True)
            (atlas_dir / "assets").mkdir(parents=True)
            (atlas_dir / "index.html").write_text("<!doctype html><div id='atlas-root'>小八图鉴</div>", encoding="utf-8")
            (atlas_dir / "styles" / "atlas.css").write_text("body{color:#edf5f2}", encoding="utf-8")
            (atlas_dir / "js" / "app.js").write_text("console.log('atlas')", encoding="utf-8")
            (atlas_dir / "assets" / "preview.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
            (atlas_dir / ".secret").write_text("hidden", encoding="utf-8")
        if create_catalog:
            (atlas_dir / "data").mkdir(parents=True, exist_ok=True)
            (atlas_dir / "data" / "catalog-zh.js").write_text("window.XIAOBA_ATLAS_CATALOG={count:264};", encoding="utf-8")
        (root / "outside.txt").write_text("outside-secret", encoding="utf-8")

        config = cfg.load(root / "none.json", {"atlas": {"dir": str(atlas_dir)}})
        config["root"] = str(root)
        self.ctx = Context(config, logs.setup(None), 0)
        self.app = App(self.ctx)
        self.module = AtlasModule(self.ctx)
        self.app.register(self.module)
        self.httpd = self.app.server()
        self.port = self.httpd.server_address[1]
        self.ctx.hosts = {"127.0.0.1:%d" % self.port}
        self.ctx.origins = {"http://127.0.0.1:%d" % self.port}
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def get(self, path, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", path, headers={"Host": host or "127.0.0.1:%d" % self.port})
        response = conn.getresponse()
        body, headers = response.read(), dict(response.getheaders())
        conn.close()
        return response.status, headers, body

    def test_serves_atlas_files_with_strict_csp_and_blocks_traversal(self):
        self.serve()
        for path in ("/atlas", "/atlas/", "/atlas/?embedded=1"):
            code, headers, body = self.get(path)
            self.assertEqual((code, headers["Content-Type"]), (200, "text/html; charset=utf-8"), path)
            self.assertIn(b"atlas-root", body)
        policy = headers["Content-Security-Policy"]
        self.assertIn("default-src 'none'", policy)
        self.assertIn("script-src http://127.0.0.1:0/atlas/;", policy)
        self.assertNotIn("script-src http://127.0.0.1:0/atlas/ 'unsafe-inline'", policy)
        self.assertIn("frame-ancestors 'self'", policy)
        self.assertIn("frame-src 'none'", policy)

        self.assertEqual(self.get("/atlas/styles/atlas.css")[1]["Content-Type"], "text/css; charset=utf-8")
        self.assertEqual(self.get("/atlas/js/app.js")[1]["Content-Type"], "text/javascript; charset=utf-8")
        code, headers, body = self.get("/atlas/assets/preview.webp")
        self.assertEqual((code, headers["Content-Type"], body), (200, "image/webp", b"RIFF\x00\x00\x00\x00WEBP"))

        # 隐藏文件、目录穿越、目录本身与缺失文件一律 404
        for path in (
            "/atlas/.secret",
            "/atlas/../outside.txt",
            "/atlas/%2e%2e/outside.txt",
            "/atlas/js/../../outside.txt",
            "/atlas//js/app.js",
            "/atlas/js/",
            "/atlas/js/missing.js",
            "/atlasx/index.html",
        ):
            self.assertEqual(self.get(path)[0], 404, path)

        # 跨站 Host 头一律 403
        self.assertEqual(self.get("/atlas/", host="evil.example")[0], 403)
        self.assertEqual(self.get("/atlas/js/app.js", host="evil.example")[0], 403)
        self.assertEqual(self.module.health()["status"], "ok")

    def test_updated_files_are_served_without_restart(self):
        self.serve()
        (self.module.dir / "index.html").write_text("<!doctype html><div>UPDATED-ATLAS</div>", encoding="utf-8")
        code, _, body = self.get("/atlas/")
        self.assertEqual(code, 200)
        self.assertIn(b"UPDATED-ATLAS", body)

    def test_health_reports_missing_index_and_missing_catalog(self):
        self.serve(create_index=False, create_catalog=False)
        self.assertEqual(self.module.health()["status"], "failed")
        self.assertEqual(self.get("/atlas")[0], 404)

    def test_health_warns_when_catalog_missing(self):
        self.serve(create_index=True, create_catalog=False)
        self.assertEqual(self.module.health()["status"], "warn")

    def test_default_config_declares_atlas_dir(self):
        config = cfg.load(Path("/nonexistent/monitor.json"))
        self.assertIn("atlas", config)
        self.assertEqual(config["atlas"]["dir"], "../小八动效与视觉图鉴库")

    def test_system_page_csp_allows_framing_atlas(self):
        from monitor_core.modules.system import SystemModule
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            config = cfg.load(root / "none.json")
            config["root"] = str(root)
            ctx = Context(config, logs.setup(None), 8799)
            sys_mod = SystemModule(ctx)
            self.assertIn("frame-src http://127.0.0.1:8799/director/ http://127.0.0.1:8799/stage/ http://127.0.0.1:8799/atlas/;", sys_mod.csp)


if __name__ == "__main__":
    unittest.main()
