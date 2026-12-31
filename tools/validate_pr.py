import subprocess
import sys
from pathlib import Path

from .catalog import read_record, records
from .inspectors import require


def check(candidate, changes, revocation=False, maintainer=False):
    base = candidate / 'registry'
    require(not base.is_symlink(), 'registry link forbidden')
    require(changes, 'no submission')
    maintenance = maintainer and any(Path(c).parts[:2] in (('registry', 'releases'), ('registry', 'permissions')) for c in changes)
    for change in changes:
        path = Path(change)
        if revocation:
            require(len(changes) == 1 and len(path.parts) == 3 and path.parts[:2] == ('registry', 'revocations') and path.suffix == '.json' and not path.exists(), 'expected one new revocation')
        elif maintenance:
            require(path.parts[:2] in (('registry', 'permissions'), ('registry', 'releases')), 'separate maintenance PR required')
            require(path.parts[1] != 'releases' or not path.exists(), 'release records are append-only')
        else:
            require(len(path.parts) == 4 and path.parts[:2] == ('registry', 'sources') and path.suffix in ('.json', '.yaml'), 'only source submissions allowed')
        require((candidate / path).is_file(), 'source removal requires maintenance review')
    sources, _, _ = records(base)
    if Path('registry').exists():
        old, history, _ = records(Path('registry'))
        if maintenance:
            for change in changes:
                path = Path(change)
                if path.parts[1] == 'releases':
                    mid = path.parts[2]
                    previous = history.get(mid, [])
                    require(not previous or read_record(candidate / path, 'release')['sequence'] > previous[-1]['sequence'], 'release sequence must advance')
        for mid, s in old.items():
            require(mid in sources and all(s[k] == sources[mid][k] for k in ('pluginId', 'loader', 'ownerGithubIds', 'permissionRef')), 'identity change requires maintenance review')


if __name__ == '__main__':
    repo = Path(sys.argv[1])
    diff = subprocess.check_output(['git', '-C', str(repo), 'diff', '--no-renames', '--name-only', '-z', 'HEAD^1', 'HEAD'])
    import os
    bot = os.getenv('PORTAL_TASK_BOT_ID')
    author = os.environ['PR_AUTHOR_ID']
    maintainers = {s.strip() for s in os.getenv('RELEASE_MAINTAINER_IDS', '').split(',') if s.strip().isdecimal()}
    changes = diff.decode().rstrip('\0').split('\0')
    if any(Path(c).parts[:1] == ('registry',) for c in changes):
        check(repo, changes, author == bot, author in maintainers)
