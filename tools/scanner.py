"""Offline worker. No cloud SDK, credentials, user paths or network required."""
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

import pefile
import yara

from .inspectors import inspect_package

RULES = Path(__file__).resolve().parents[1] / 'security/yara-rules/godot.yar'


def block_pe(header):
    try:
        pe = pefile.PE(data=header, fast_load=True)
    except pefile.PEFormatError as error:
        raise ValueError('invalid PE header') from error
    pe.close()
    raise ValueError('native PE executable')


def static_checks(package, extracted):
    identity = inspect_package(package, on_native=block_pe)
    findings = []
    rules = yara.compile(filepath=str(RULES), includes=False, error_on_warning=True)
    with ZipFile(package) as archive:
        for index, entry in enumerate(archive.infolist()):
            if entry.is_dir():
                continue
            # Flat generated names: never materialize an untrusted path.
            target = extracted / str(index)
            with archive.open(entry) as src, target.open('xb') as dst:
                while chunk := src.read(65536):
                    dst.write(chunk)
            with target.open('rb') as stream:
                magic = stream.read(8)
            suffix = Path(entry.filename).suffix.lower()
            if suffix in ('.pck', '.zip', '.7z', '.rar', '.tar', '.gz', '.bin', '.gdc', '.res', '.scn') or magic.startswith((b'GDPC', b'PK\x03\x04', b'7z\xbc\xaf', b'Rar!')):
                findings.append({'ruleId': 'OpaqueResource', 'entry': index})
            for match in rules.match(filepath=str(target), timeout=5):
                findings.append({'ruleId': match.rule, 'entry': index})
            if len(findings) > 256:
                raise ValueError('too many findings')
    return identity, findings


def scan(package):
    with package.open('rb') as src:
        digest = hashlib.file_digest(src, 'sha256').hexdigest()
    result = dict(artifactSha256=digest, result='ERROR', findings=[], scannerVersions={'yara': yara.__version__, 'pefile': pefile.__version__})
    with TemporaryDirectory() as work:
        try:
            result['identity'], result['findings'] = static_checks(package, Path(work))
        except (ValueError, BadZipFile, NotImplementedError):
            result.update(result='BLOCK', ruleId='LOAD-001')
            return result
        try:
            version = subprocess.check_output(['clamscan', '--version'], timeout=10, text=True).strip()
            result['scannerVersions']['clamav'] = version
            proc = subprocess.run(['clamscan', '--fail-if-cvd-older-than=2', '--alert-exceeds-max=yes', '--max-filesize=70M', '--max-scansize=320M', '--recursive', '--no-summary', '--infected', str(package), work], capture_output=True, timeout=120)
        except (OSError, subprocess.SubprocessError):
            result['ruleId'] = 'SCAN-001'
            return result
        if proc.returncode == 1:
            result.update(result='BLOCK', ruleId='MAL-001')
        elif proc.returncode or proc.stderr:
            result['ruleId'] = 'SCAN-001'
        else:
            result['result'] = 'WARNING' if result['findings'] else 'PASS'
    return result


if __name__ == '__main__':
    if sys.argv[1] == '--versions':
        subprocess.run(['clamscan', '--fail-if-cvd-older-than=2', '--no-summary', '--infected', str(RULES)], check=True, timeout=120)
        version = subprocess.check_output(['clamscan', '--version'], timeout=10, text=True).strip()
        print(json.dumps(dict(yara=yara.__version__, pefile=pefile.__version__, clamav=version)))
    else:
        print(json.dumps(scan(Path(sys.argv[1])), sort_keys=True))
