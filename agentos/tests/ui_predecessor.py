"""Independent predecessor for install tests. Never trusts candidate UI row values."""
import hashlib
import json
import os
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
PREVIOUS_1640='9acd68b3974f51ae8d7fd82d06c634af821b8d3e0f6af51112c686979041e4a1'
UI_1640='05aded7afa5e9bd5ddc40848c6371ff881a4c3688f5ab2f3e722689206b94f5c'


def previous_listing():
    bound=json.loads((ROOT/'docs/DEPLOYMENT.json').read_bytes())['from_source_manifest_sha256']
    if bound==PREVIOUS_1640:
        raw=(ROOT/'tests/fixtures/review-ui-v1.6.40.json').read_bytes()
        digest=UI_1640
        version='1.6.40'
    else:
        # Later releases do not have to edit protected tests to rotate a fixture.
        base=Path(os.environ['XIAOBA_TEST_PREDECESSOR']).resolve(strict=True)
        if base==ROOT:
            raise ValueError('predecessor cannot be current source')
        manifest=(base/'SOURCE_MANIFEST.json').read_bytes()
        if hashlib.sha256(manifest).hexdigest()!=bound:
            raise ValueError('wrong predecessor source')
        files=json.loads(manifest)['files']
        def verified(name):
            data=(base/name).read_bytes()
            if hashlib.sha256(data).hexdigest()!=files[name]:
                raise ValueError('predecessor file mismatch')
            return data
        import tomllib
        version=tomllib.loads(verified('pyproject.toml').decode())['project']['version']
        rel='src/xiaoba_agentos/review_ui_assets/manifest.json'
        raw=verified(rel)
        digest=files[rel]
    if hashlib.sha256(raw).hexdigest()!=digest:
        raise ValueError('unverified UI listing')
    return version, raw
