"""Optional reader discovery and installation."""
import importlib.util
import shutil
import subprocess
import sys

PACKAGES = {'pymupdf': 'fitz', 'pymupdf4llm': 'pymupdf4llm', 'ebooklib': 'ebooklib', 'markdownify': 'markdownify', 'mobi': 'mobi', 'pypdf': 'pypdf'}


def available(module):
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def report(install=False):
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
    return {'backends': {
        'pdf': [p for p in ('pymupdf4llm', 'pymupdf', 'pypdf') if p in installed],
        'epub': [p for p, requirement in [('pymupdf', ['pymupdf']), ('ebooklib+markdownify', ['ebooklib', 'markdownify']), ('stdlib', [])] if all(x in installed for x in requirement)],
        'mobi': [p for p, ok in [('pymupdf', 'pymupdf' in installed), ('calibre', bool(shutil.which('ebook-convert'))), ('mobi', 'mobi' in installed)] if ok]},
        'installed': installed, 'missing': [p for p in PACKAGES if p not in installed], 'install_log': log}
