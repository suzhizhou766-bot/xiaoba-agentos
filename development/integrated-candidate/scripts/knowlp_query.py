#!/usr/bin/env python3
"""Read-only bridge into the existing KnowLP module; never records feedback."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import math
import os
import re
import sys
import subprocess
import time
import warnings
from pathlib import Path


def _fail(code: str) -> int:
    # Backend errors may contain private query text, paths, or raw excerpts.
    print(code, file=sys.stderr)
    return 2


def _legacy_ripgrep(module, module_path: Path) -> bool:
    # The known KnowLP MCP adapter exposes a dispatcher and two wrapper
    # callables. Don't change the contract of the other configured adapters.
    engines = getattr(module, "ENGINE_MAP", None)
    rg = getattr(module, "_search_ripgrep", None)
    graph = getattr(module, "_search_knowlp", None)
    return (module_path.name == "knowlp_mcp.py" and isinstance(engines, dict)
            and callable(rg) and callable(graph)
            and engines.get("ripgrep") is rg and engines.get("knowlp") is graph)


def _rg_hits(vault: Path, query: str, limit: int) -> tuple[list, bool]:
    """Keep the legacy regex search but consume ripgrep's structured events.

    ripgrep exit 1 with no match is normal. A missing binary, timeout or
    nonzero error is not a miss, even if ripgrep produced partial output.
    """
    env = dict(os.environ)
    env.pop("RIPGREP_CONFIG_PATH", None)
    result = subprocess.run(
        ["rg", "--json", "--no-config", "--line-number", "--with-filename",
         "--max-count", "1", "--ignore-case", "--iglob", "*.md",
         "--glob", "!.obsidian/**", "--glob", "!.trash/**",
         "-e", query, str(vault)],
        capture_output=True, timeout=15, encoding="utf-8", errors="strict",
        check=False, env=env,
    )
    if result.returncode not in (0, 1):
        raise RuntimeError("ripgrep_exit")
    hits, degraded = [], bool(result.stderr.strip())
    for line in result.stdout.split("\n"):
        if not line:
            continue
        event = json.loads(line)
        if not isinstance(event, dict):
            raise ValueError("ripgrep_bad_event")
        if event.get("type") != "match":
            continue
        data = event.get("data")
        if not isinstance(data, dict):
            raise ValueError("ripgrep_bad_match")
        path, content = data.get("path"), data.get("lines")
        text_path = path.get("text") if isinstance(path, dict) else None
        text_line = content.get("text") if isinstance(content, dict) else None
        line_number = data.get("line_number")
        if (not isinstance(text_path, str) or not isinstance(text_line, str)
                or type(line_number) is not int or line_number < 1):
            # ripgrep uses base64 data for non-UTF-8 filenames or content;
            # they cannot be verified by the Markdown reader.
            degraded = True
            continue
        try:
            relative = Path(text_path).relative_to(vault)
        except ValueError:
            degraded = True
            continue
        if not relative.parts or ".." in relative.parts:
            degraded = True
            continue
        if len(hits) < limit:
            hits.append({"title": str(relative), "path": str(relative),
                         "source": "ripgrep", "sub_source": f"line {line_number}",
                         "score": 0.7, "snippet": text_line.strip()[:200], "type": "content"})
    if (result.returncode == 1 and hits) or (result.returncode == 0 and not hits):
        degraded = True
    return hits, degraded


def _with_checked_legacy_ripgrep(module, vault: Path, query: str, limit: int) -> tuple[dict, bool]:
    started = time.monotonic()
    graph = {}
    degraded = False
    try:
        result = module.knowlp_search(query, limit=limit, engines=["knowlp"])
        if (not isinstance(result, dict) or result.get("error") is not None
                or not isinstance(result.get("hits"), list)):
            degraded = True
        else:
            graph = result
    except Exception:
        degraded = True
    try:
        hits_rg, warned = _rg_hits(vault, query, limit)
        degraded |= warned
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        hits_rg, degraded = [], True
    hits = []
    for hit in [*graph.get("hits", []), *hits_rg]:
        score = hit.get("score", 0) if isinstance(hit, dict) else None
        if (not isinstance(hit, dict) or not isinstance(hit.get("path"), str)
                or not hit["path"].strip() or type(score) not in (int, float)
                or (isinstance(score, float) and not math.isfinite(score))):
            degraded = True
            continue
        hits.append(hit)
    hits.sort(key=lambda hit: hit.get("score", 0), reverse=True)
    hits = hits[:limit]
    engines_used = graph.get("engines_used")
    engines_used = [s for s in engines_used if isinstance(s, str)] if isinstance(engines_used, list) else []
    if hits_rg and "ripgrep" not in engines_used:
        engines_used.append("ripgrep")
    return {"query": query, "total": len(hits), "engines_used": engines_used,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
            "hits": hits}, degraded


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--module", required=True)
    parser.add_argument("--vault", required=True)
    parser.add_argument("--graph-dir", required=True)
    parser.add_argument("--query", required=True)
    parser.add_argument("--limit", type=int, default=6)
    parser.add_argument("--caller", default="")
    args = parser.parse_args()
    os.environ["KNOWLP_VAULT"] = args.vault
    os.environ["KNOWLP_GRAPH_DIR"] = args.graph_dir
    os.environ.setdefault("KNOWLP_FORCE_NGRAM", "1")
    if isinstance(args.caller, str) and args.caller.strip():
        os.environ["KNOWLP_CALLER"] = args.caller.strip()[:32]
    warnings.filterwarnings(
        "ignore",
        message=r"Field 'lifespan' has an incomplete definition:.*unresolved forward reference.*",
    )
    if not 1 <= args.limit <= 100:
        return _fail("knowlp_invalid_response")
    diagnostic = io.StringIO()
    ignored_stdout = io.StringIO()
    try:
        with redirect_stderr(diagnostic), redirect_stdout(ignored_stdout):
            module_path = Path(args.module).resolve()
            sys.path.insert(0, str(module_path.parent))
            spec = importlib.util.spec_from_file_location("xiaoba_knowlp_runtime", str(module_path))
            if not spec or not spec.loader:
                raise ImportError("KnowLP module loader unavailable")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
    except Exception:
        return _fail("knowlp_module_unavailable")
    legacy = _legacy_ripgrep(module, module_path)
    backend_warning = False
    try:
        with redirect_stderr(diagnostic), redirect_stdout(ignored_stdout):
            if legacy:
                result, backend_warning = _with_checked_legacy_ripgrep(
                    module, Path(args.vault).resolve(strict=True), args.query, args.limit,
                )
            else:
                result = module.knowlp_search(args.query, limit=args.limit, engines=["knowlp", "ripgrep"])
    except Exception:
        return _fail("knowlp_backend_error")

    # Legacy KnowLP can log an engine error but still return a syntactically
    # valid list. Detect the known legacy diagnostics without promoting ordinary
    # warnings (or an empty engines_used list) to failures.
    if re.search(r"^\s*(?:\[KnowLP\]\s+Error:|\[knowlp-mcp\]\s+\[[^\]]+\]\s+error:)",
                 diagnostic.getvalue(), re.MULTILINE | re.IGNORECASE):
        if not legacy:
            return _fail("knowlp_backend_error")
        backend_warning = True
    if legacy and backend_warning and not result.get("hits"):
        return _fail("knowlp_backend_error")
    if not isinstance(result, dict):
        return _fail("knowlp_invalid_response")
    if "error" in result and result["error"] is not None:
        return _fail("knowlp_backend_error")
    hits = result.get("hits")
    if not isinstance(hits, list):
        return _fail("knowlp_invalid_response")
    valid_hits = [
        hit for hit in hits
        if isinstance(hit, dict) and isinstance(hit.get("path"), str) and hit["path"].strip()
    ]
    if hits and not valid_hits:
        return _fail("knowlp_invalid_response")
    dropped_invalid_hit = len(valid_hits) != len(hits)
    if dropped_invalid_hit:
        result = {**result, "hits": valid_hits}
        if "total" in result:
            result["total"] = len(valid_hits)
    try:
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError):
        return _fail("knowlp_invalid_response")
    if backend_warning:
        print("knowlp_partial_failure", file=sys.stderr)
    elif dropped_invalid_hit or diagnostic.getvalue().strip() or ignored_stdout.getvalue().strip():
        print("knowlp_backend_warning", file=sys.stderr)
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
