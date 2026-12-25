"""Render the bounded visual slot of an isolated monitor source checkout only."""
from pathlib import Path
import argparse
import sys

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    src = root.parents[1] / 'monitor'
    if root.name != 'integrated-candidate' or root.parent.name != 'development':
        raise SystemExit('requires a development checkout')
    sys.path.insert(0, str(root / "src"))
    from xiaoba_agentos.release_policy import render_visual
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true')
    opts = parser.parse_args()
    page, data = src / 'xiaoba-monitor.html', src / 'tools/visual.json'
    if any(p.is_symlink() for p in (src, data.parent, data, page)) or page.stat().st_nlink != 1:
        raise SystemExit('refusing links')
    old = page.read_bytes()
    new = render_visual(old, data.read_bytes())
    if new != old:
        if opts.check:
            raise SystemExit('visual block is stale')
        page.write_bytes(new)
    print('visual block checked' if opts.check else 'visual block rendered')
