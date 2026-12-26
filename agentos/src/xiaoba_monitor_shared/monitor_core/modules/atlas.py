"""小八动效与视觉图鉴库模块：将已建成的本地离线图鉴库以同源视图并入监看中心（/atlas/）。

设计对齐 3D 导演台 StageModule：
- 纯静态同源托管在 /atlas/ 下，不额外启动子进程、不占额外端口；
- 每次请求按实时磁盘读取，更新图鉴库目录后刷新页面即生效，无需重启监看中心；
- 严格本地 CSP（default-src 'none'，无内联脚本、无外链 CDN、无 eval、禁止嵌套其他页面），
  无法触碰裁决中心或 Key 池接口；
- 路径穿越、隐藏文件、符号链接越界一律拦截返回 404。
"""
from .. import config as cfg
from ..web import Response, Route
from . import Module

TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".md": "text/plain; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
}


class AtlasModule(Module):
    id, title, kind = "atlas", "动效图鉴", "view"

    def __init__(self, ctx):
        super().__init__(ctx)
        atlas_cfg = ctx.config.get("atlas") or {}
        self.dir = cfg.resolve(ctx.config, atlas_cfg.get("dir", "../小八动效与视觉图鉴库"))
        own = "http://127.0.0.1:%d/atlas/" % ctx.port
        # 与监看页面同源以稳定使用 localStorage，但仅允许加载自身 /atlas/ 静态资源：
        # 连不了裁决、Key 池等接口，禁止内联脚本，也不能再嵌套别的页面。
        self.csp = (
            "default-src 'none'; "
            "script-src %s; "
            "style-src %s 'unsafe-inline'; "
            "img-src %s data: blob:; "
            "font-src %s data:; "
            "connect-src %s data: blob:; "
            "frame-ancestors 'self'; "
            "frame-src 'none'; "
            "base-uri 'none'; "
            "form-action 'none'"
            % ((own,) * 5)
        )

    def routes(self):
        return [
            Route("GET", "/atlas", self.page, "page"),
            Route("GET", "/atlas/", self.file, "page", prefix=True),
        ]

    def _resolve(self, url_path):
        """把 /atlas/ 下的地址对应到图鉴库里的普通文件；隐藏文件与越出目录的一律拒绝。"""
        relative = url_path[len("/atlas/"):] or "index.html"
        parts = relative.split("/")
        if any(not part or part.startswith(".") or "\\" in part or "\x00" in part for part in parts):
            return None
        root = self.dir.resolve()
        path = root.joinpath(*parts).resolve()
        if root != path and root not in path.parents:
            return None
        return path if path.is_file() else None

    def health(self):
        if not (self.dir / "index.html").is_file():
            return {"status": "failed", "detail": "找不到动效图鉴库入口：%s" % self.dir}
        if not (self.dir / "data" / "catalog-zh.js").is_file():
            return {"status": "warn", "detail": "缺少动效图鉴中文数据包：%s" % (self.dir / "data" / "catalog-zh.js")}
        return {"status": "ok", "detail": "图鉴库就绪"}

    def _send(self, path):
        try:
            body = path.read_bytes()
        except OSError:
            return Response(404, "找不到动效图鉴库文件".encode("utf-8"), "text/plain; charset=utf-8")
        return Response(200, body, TYPES.get(path.suffix.lower(), "application/octet-stream"), csp=self.csp)

    def page(self, req):
        path = self._resolve("/atlas/")
        if path is None:
            return Response(404, ("找不到动效图鉴库入口：%s" % self.dir).encode("utf-8"), "text/plain; charset=utf-8")
        return self._send(path)

    def file(self, req):
        path = self._resolve(req.path)
        if path is None:
            return Response(404, "找不到这个图鉴资源".encode("utf-8"), "text/plain; charset=utf-8")
        return self._send(path)
