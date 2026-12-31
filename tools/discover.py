"""Discover public release metadata only; candidate issues never trigger publication."""
import json
import os
import re
import subprocess
import time
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path

from .catalog import records
from .inspectors import LIMIT, require


def eligible(record):
    return record['source']['type'] == 'github' and record['sync']['mode'] in ('automatic', 'assisted')


def candidate(record, repo, release, history):
    source = record['source']
    require(repo['id'] == source['repositoryId'] and not repo['private'] and not repo['archived'], 'repository_changed')
    require(not release['draft'] and not release['prerelease'], 'unstable_release')
    pattern = record['sync'].get('assetPattern', '*')
    assets = [a for a in release['assets'] if a['state'] == 'uploaded' and 0 < a['size'] <= LIMIT
              and re.fullmatch(r'[a-zA-Z0-9_.-]+\.[zZ][iI][pP]', a['name']) and fnmatchcase(a['name'], pattern)]
    require(len(assets) == 1, 'ambiguous_or_missing_zip')
    file = assets[0]
    require(type(file['id']) is int and file['id'] > 0, 'invalid_asset')
    if any(r['artifacts'][0]['origin']['fileId'] == str(file['id']) for r in history):
        return None
    if record.get('submission', {}).get('assetId') == file['id']:
        return None
    return file


def api(path, *args):
    for delay in (0, 2, 4):
        if delay:
            time.sleep(delay)
        result = subprocess.run(['gh', 'api', path, *args], capture_output=True, timeout=45)
        if not result.returncode:
            return json.loads(result.stdout)
        if '--method' in args or not re.search(rb'HTTP (429|5\d\d)', result.stderr):
            break
    raise ValueError('github_api_error')


def main():
    base = Path('registry')
    if not base.exists():
        print('No registered sources')
        return
    sources, releases, _ = records(base)
    issues = 'repos/{owner}/{repo}/issues'
    seen = None
    failed = False
    for mid, record in sources.items():
        if not eligible(record):
            continue
        now = datetime.now(UTC).isoformat()
        state = dict(modId=mid, lastCheckedAt=now, errorCode=None)
        try:
            path = 'repos/' + record['source']['url'].removeprefix('https://github.com/')
            repo = api(path)
            file = candidate(record, repo, api(path + '/releases/latest'), releases.get(mid, []))
            if file:
                if seen is None:
                    pages = api(issues + '?state=all&per_page=100&creator=github-actions%5Bbot%5D', '--paginate', '--slurp')
                    seen = {issue['title'] for page in pages for issue in page if 'pull_request' not in issue}
                title = f"[候选] {mid} / {repo['id']} / {file['id']}"
                state['candidate'] = title
                if title not in seen:
                    body = (f"来源：{record['source']['url']}/releases/latest\n\n附件：`{file['name']}`（{file['size']} 字节）"
                            f"\n\n仅发现元数据，未下载。请核实授权、仓库与附件 ID，再按投稿流程扫描和审核。")
                    api(issues, '--method', 'POST', '-f', 'title=' + title, '-f', 'body=' + body)
                    seen.add(title)
            state['lastSuccessfulSync'] = datetime.now(UTC).isoformat()
        except (ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
            state['errorCode'] = str(exc) if type(exc) is ValueError else type(exc).__name__
            failed = True
        print(json.dumps(state, ensure_ascii=False))
    if failed:
        raise SystemExit('One or more sources failed discovery; see per-source status above')


if __name__ == '__main__':
    main()
