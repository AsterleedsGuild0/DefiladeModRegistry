import subprocess
import sys
from pathlib import Path

from .catalog import records
from .inspectors import require


def check(candidate, changes, revocation=False):
    base = candidate / 'registry'
    require(not base.is_symlink(), 'registry link forbidden')
    require(changes, 'no submission')
    for change in changes:
        path = Path(change)
        if revocation:
            require(len(changes) == 1 and len(path.parts) == 3 and path.parts[:2] == ('registry', 'revocations') and path.suffix == '.json' and not path.exists(), 'expected one new revocation')
        else:
            require(len(path.parts) == 4 and path.parts[:2] == ('registry', 'sources') and path.suffix in ('.json', '.yaml'), 'only source submissions allowed')
        require((candidate / path).is_file(), 'source removal requires maintenance review')
    sources, _, _ = records(base)
    if Path('registry').exists():
        old, _, _ = records(Path('registry'))
        for mid, s in old.items():
            require(mid in sources and all(s[k] == sources[mid][k] for k in ('pluginId', 'loader', 'ownerGithubIds', 'permissionRef')), 'identity change requires maintenance review')


if __name__ == '__main__':
    repo = Path(sys.argv[1])
    diff = subprocess.check_output(['git', '-C', str(repo), 'diff', '--no-renames', '--name-only', '-z', 'HEAD^1', 'HEAD'])
    import os
    bot = os.getenv('PORTAL_TASK_BOT_ID')
    check(repo, diff.decode().rstrip('\0').split('\0'), bool(bot and os.getenv('PR_AUTHOR_ID') == bot))
