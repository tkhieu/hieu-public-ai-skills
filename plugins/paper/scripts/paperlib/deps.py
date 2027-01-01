"""Optional backend discovery and installation."""
import importlib.util
import shutil
import subprocess
import sys

from .core import PaperError

PACKAGES = {'pymupdf': 'fitz', 'pypdf': 'pypdf'}


def available(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def report(install=False, offline=False):
    if install and offline:
        raise PaperError('NETWORK_ERROR', 'Cannot install packages while --offline.',
                          'Remove --offline to run deps --install, or run it separately first.')
    log = []
    missing = [package for package, module in PACKAGES.items() if not available(module)]
    if install:
        for package in [p for p in missing if p != 'pypdf']:
            attempts = [[sys.executable, '-m', 'pip', 'install', '--user', package],
                        [sys.executable, '-m', 'pip', 'install', package],
                        [sys.executable, '-m', 'pip', 'install', '--break-system-packages', package]]
            for command in attempts:
                try:
                    result = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)
                    log.append({'package': package, 'command': command, 'ok': result.returncode == 0,
                                'message': (result.stdout + result.stderr)[-500:]})
                    if result.returncode == 0:
                        break
                except (OSError, subprocess.TimeoutExpired) as exc:
                    log.append({'package': package, 'command': command, 'ok': False, 'message': str(exc)})
        importlib.invalidate_caches()
    installed = [p for p, module in PACKAGES.items() if available(module)]
    has_fitz = 'pymupdf' in installed
    return {'backends': {
        'pdf_text': [p for p in ('pymupdf', 'pypdf') if p in installed],
        'pdf_figures': ['pymupdf'] if has_fitz else [],
        'eps': ['gs'] if shutil.which('gs') else []},
        'installed': installed, 'missing': [p for p in PACKAGES if p not in installed], 'install_log': log}
