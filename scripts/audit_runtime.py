"""Keep pip-audit blocking except for the removed ImageMath module in our image."""
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
MANIFESTS = (ROOT / 'requirements.txt', ROOT / 'mtproto/requirements.txt')
IMAGEMATH = {'CVE-2026-137940', 'GHSA-rr9w-vmjp-9cg9'}
PIN_WARNINGS = ('WARNING:pip_audit._cli:--no-deps is supported, ',
                'WARNING:pip_audit._cli:Consider using a tool like ')


def canonical(name):
    if not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9._-]*[a-zA-Z0-9])?', name):
        raise ValueError('Invalid runtime package name')
    return re.sub(r'[-_.]+', '-', name).lower()


def runtime_pins():
    """Accept only the simple, exact release pins used by both runtime images."""
    pins = {}
    for path in MANIFESTS:
        count = 0
        for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            match = re.fullmatch(r'(\S+)\s*==\s*([0-9]+(?:\.[0-9]+)*)(?:\s+#.*)?', line)
            if not match:
                raise ValueError(f'Expected an exact runtime pin in {path.name} line {number}')
            name, version = canonical(match[1]), match[2]
            if pins.setdefault(name, version) != version:
                raise ValueError(f'Conflicting runtime versions for {name}')
            count += 1
        if not count:
            raise ValueError(f'Empty runtime manifest: {path}')
    return pins


def review(report, pins=None):
    if (not isinstance(report, dict) or not isinstance(report.get('dependencies'), list)
            or report.get('fixes') != []):
        raise ValueError('Invalid pip-audit report')
    remaining = runtime_pins() if pins is None else pins.copy()
    findings = []
    for dep in report['dependencies']:
        if (not isinstance(dep, dict) or 'skip_reason' in dep
                or not isinstance(dep.get('vulns'), list)):
            raise ValueError('Missing or incomplete audit results')
        name = canonical(dep.get('name'))
        if name not in remaining or remaining.pop(name) != dep.get('version'):
            raise ValueError(f'Unexpected, duplicate or mismatched audit target: {name}')
        for vuln in dep['vulns']:
            if (not isinstance(vuln, dict) or not isinstance(vuln.get('aliases'), list)
                    or not isinstance(vuln.get('fix_versions'), list)):
                raise ValueError('Incomplete vulnerability record')
            ids = [vuln.get('id'), *vuln['aliases']]
            if not all(isinstance(i, str) and re.fullmatch(r'[a-zA-Z0-9._-]+', i) for i in ids):
                raise ValueError('Invalid vulnerability identifier')
            # Only the exact reviewed advisory qualifies, and only until a fix appears.
            removed = (name == 'pillow' and dep['version'] == '13.0.0'
                       and len(dep['vulns']) == 1 and len(ids) == len(IMAGEMATH)
                       and set(ids) == IMAGEMATH and not vuln['fix_versions'])
            findings.append((name, vuln['id'], removed))
    if remaining:
        raise ValueError('Unaudited runtime packages: ' + ', '.join(sorted(remaining)))
    return findings


def main():
    pins = runtime_pins()
    result = subprocess.run([
        sys.executable, '-m', 'pip_audit', '--strict', '--no-deps', '--disable-pip',
        '--format', 'json', '--aliases', 'on', '--desc', 'off', '--progress-spinner', 'off',
        *(arg for path in MANIFESTS for arg in ('-r', str(path)))
    ], capture_output=True, text=True, timeout=180)
    sys.stderr.write(result.stderr)
    if result.returncode not in (0, 1):
        result.check_returncode()
    findings = review(json.loads(result.stdout), pins)
    # pip-audit 2.10.1 also uses exit 1 for operational failures. Require its
    # complete summary to agree with the machine-readable report and exit code.
    count, packages = len(findings), len({name for name, _, _ in findings})
    summary = (f'Found {count} known {"vulnerability" if count == 1 else "vulnerabilities"} '
               f'in {packages} {"package" if packages == 1 else "packages"}'
               if findings else 'No known vulnerabilities found')
    # Permit only the pinned scanner's advice about --no-deps before the final
    # summary. A partial scan, extra diagnostic or later traceback must fail.
    lines = result.stderr.strip().splitlines()
    if (result.returncode != int(bool(findings)) or not lines or lines[-1] != summary
            or any(not line.startswith(PIN_WARNINGS) for line in lines[:-1])):
        raise RuntimeError('pip-audit did not complete consistently')
    for package, advisory, removed in findings:
        if removed:
            print(f'::warning::{package} {advisory} has no fixed release. '
                  'Both dashboard architectures must verify ImageMath is absent.')
        else:
            print(f'::error::{package} {advisory} requires remediation.')
    return int(any(not removed for _, _, removed in findings))


if __name__ == '__main__':
    sys.exit(main())
