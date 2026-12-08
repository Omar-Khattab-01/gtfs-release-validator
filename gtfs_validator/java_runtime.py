"""Per-user Java selection, without installing Java or changing system PATH."""
import json
import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from .cache_store import cache_root
from .input_paths import normalize_path


JAVA_SETUP = ('Run configure_java.bat in the validator folder and select the Eclipse folder '
              'containing eclipse.exe, or its bundled java.exe. This only needs to be done once on each device.')


@lru_cache(maxsize=16)
def _probe_version(executable: str, identity: tuple, options: tuple) -> tuple[int, str]:
    # Identity and inherited JVM options keep a verified runtime reusable across
    # the four exports, without retaining stale results after a Java replacement.
    process = subprocess.run([executable, '-version'], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True, errors='replace', timeout=20)
    output = (process.stdout or '').strip()
    match = re.search(r'^\s*(?:openjdk|java)\s+(?:version\s+)?"?(\d+)(?:\.(\d+))?', output, re.MULTILINE | re.IGNORECASE)
    major = int(match[2] or 0) if match and match[1] == '1' else int(match[1]) if match else 0
    if process.returncode != 0:
        detail = next((line.strip() for line in output.splitlines() if line.strip()), 'Version check failed')
        raise ValueError(f'Java could not start: {executable}. {detail[:240]}. {JAVA_SETUP}')
    return major, output


def validate_java(executable: str | Path) -> tuple[Path, str]:
    path = Path(normalize_path(executable)).expanduser().resolve()
    if path.name.lower() not in {'java', 'java.exe'} or not path.is_file():
        raise ValueError(f'Java executable was not found: {path}. {JAVA_SETUP}')
    try:
        stat = path.stat()
        major, output = _probe_version(str(path), (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns),
                                      tuple(os.environ.get(name, '') for name in ('JAVA_TOOL_OPTIONS','JDK_JAVA_OPTIONS','_JAVA_OPTIONS')))
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f'Could not check Java: {path}. {str(exc)[:240]}. {JAVA_SETUP}') from exc
    if major < 17:
        detected = f'Java {major}' if major else 'an unrecognized Java runtime'
        raise ValueError(f'MobilityData requires Java 17 or newer. Found {detected} at {path}. {JAVA_SETUP}')
    return path, output


def settings_path() -> Path:
    override = os.environ.get('GTFS_VALIDATOR_SETTINGS_FILE')
    return Path(override).expanduser().resolve() if override else cache_root().parent / 'settings.json'


def find_java() -> str | None:
    path = settings_path()
    if path.exists():
        try:
            selected = json.loads(path.read_text(encoding='utf-8')).get('java_executable')
        except (OSError, ValueError, AttributeError) as exc:
            raise ValueError('Cannot read Java settings. Run configure_java.bat again.') from exc
        if selected:
            if not Path(selected).is_file():
                raise ValueError('Saved Java runtime moved or is missing. Run configure_java.bat again.')
            executable, _ = validate_java(selected)
            return str(executable)
    name = 'java.exe' if os.name == 'nt' else 'java'
    candidates = [Path(normalize_path(os.environ[key])) / 'bin' / name
                  for key in ('JAVA_HOME','JDK_HOME') if os.environ.get(key)]
    if found := shutil.which('java'):
        candidates.append(Path(found))
    errors = []
    for candidate in dict.fromkeys(candidates):
        if not candidate.is_file():
            continue
        try:
            executable, _ = validate_java(candidate)
            return str(executable)
        except ValueError as exc:
            errors.append(str(exc))
    if errors:
        raise ValueError(errors[-1])
    return None


def select_java(location: str) -> tuple[Path, str]:
    root = Path(normalize_path(location)).expanduser().resolve()
    if root.is_file() and root.name.lower() == 'eclipse.exe':
        root = root.parent
    candidates = [root] if root.is_file() else [root / 'bin' / 'java.exe', root / 'java.exe']
    if root.is_dir():
        ini = root / 'eclipse.ini'
        if ini.is_file():
            lines = ini.read_text(encoding='utf-8-sig').splitlines()
            if '-vm' in lines and lines.index('-vm') + 1 < len(lines):
                vm = Path(lines[lines.index('-vm') + 1].strip())
                vm = vm if vm.is_absolute() else root / vm
                candidates.insert(0, vm / 'java.exe' if vm.is_dir() else vm.with_name('java.exe'))
        candidates.extend(sorted(root.glob('plugins/org.eclipse.justj.openjdk.hotspot.jre.full.win32.*/jre/bin/java.exe'), reverse=True))
    errors = []
    for executable in dict.fromkeys(candidates):
        if executable.name.lower() not in {'java.exe', 'java'} or not executable.is_file():
            continue
        try:
            return validate_java(executable)
        except ValueError as exc:
            errors.append(str(exc))
    if errors:
        raise ValueError(errors[-1])
    raise ValueError(f'No working Java 17+ found. {JAVA_SETUP}')


def save_java(location: str) -> tuple[Path, str]:
    executable, version = select_java(location)
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # No batch script is generated or executed from user-provided text.
    path.write_text(json.dumps({'java_executable': str(executable)}, indent=2), encoding='utf-8')
    return executable, version


def main() -> int:
    print('One-time Java setup. No administrator rights or system PATH changes needed.')
    print('Use a runtime your agency permits running outside Eclipse.')
    try:
        location = input('Paste your Eclipse folder path (or java.exe path): ')
        executable, version = save_java(location)
        print(version)
        print(f'Saved: {executable}\nSettings: {settings_path()}')
        print('Now run setup_mobilitydata.bat once, then start_windows.bat normally.')
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, EOFError) as exc:
        print(f'Java setup failed: {exc}')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
