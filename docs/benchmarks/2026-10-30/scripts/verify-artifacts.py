import hashlib
import json
from pathlib import Path
import re
import urllib.parse
import urllib.request

root = Path(__file__).resolve().parents[1]
archive = root / 'docs/benchmarks/2026-10-30'
report = archive / 'report'
checks = []
for path in (report / 'raw').glob('*.json'):
    assert hashlib.sha256(path.read_bytes()).hexdigest().startswith(path.name.split('-')[0]), path
    checks.append('hash ' + path.name)
for name in ['cpu-default', 'cpu-penalties', 'vulkan-default', 'cpu-draft']:
    original = root / 'build-speed-oct29' / (name + '.json')
    saved = archive / 'raw' / original.name
    assert original.read_bytes() == saved.read_bytes(), name
    result = json.loads(saved.read_text())
    assert result['completed'] and len(result['runs']) == 16
    for row in result['summary']:
        assert row['pairs'] == 8 and row['confirmation_eligible']
        assert row['paired_outputs_equal'] and row['outputs_stable_within_each_version']
    checks.append('complete, continuous, identical outputs ' + name)
html = (report / 'index.html').read_text(encoding='utf-8')
targets = set(re.findall(r'(?:src|href)="([^"#]+)"', html))
for target in sorted(targets):
    if urllib.parse.urlparse(target).scheme:
        continue
    with urllib.request.urlopen('http://127.0.0.1:17777/speed/' + target, timeout=15) as response:
        assert response.status == 200, target
        body = response.read()
    assert body == (report / target).read_bytes(), target
    checks.append('HTTP bytes ' + target)
with urllib.request.urlopen('http://127.0.0.1:17777/api/config', timeout=30) as response:
    config = json.load(response)
assert all(row['available'] for row in config['candidates'])
assert '480b3400d' in next(row for row in config['candidates'] if row['id'] == 'modified')['revision']
snapshot = {'checks': checks, 'interface': config['candidates'], 'all_passed': True}
(archive / 'validation/artifact-checks.json').write_text(json.dumps(snapshot, indent=2) + '\n', encoding='utf-8')
print(f'{len(checks)} artifact checks passed; final build available in the local interface.')
