"""Read-only host fingerprint and contamination checks."""
from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path
import platform
import sys
import time

from perf.collectors import snapshot_tree, system_state
from perf.evidence import command, sha, timestamp


def cpu_ticks():
    parts = Path('/proc/stat').read_text().splitlines()[0].split()[1:9]
    ticks = list(map(int, parts))
    return sum(ticks), ticks[3] + ticks[4]


def capture(*, busy_seconds=0):
    versions = {}
    for name in ('PyQt6', 'PyQt6-Qt6', 'mutagen', 'numpy', 'pytest'):
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            versions[name] = None
    probes = {
        'cpu': ['lscpu'], 'ram': ['free', '-b'],
        'storage': ['lsblk', '-J', '-o', 'NAME,MODEL,SIZE,FSTYPE,MOUNTPOINTS'],
        'filesystem': ['findmnt', '-J', '-T', str(Path.cwd())],
        'rustc': ['rustc', '-Vv'], 'cargo': ['cargo', '--version'],
        'ffmpeg': ['ffmpeg', '-version'], 'pipewire': ['pw-cli', '--version'],
        'audio_route': ['wpctl', 'status', '-n'],
        'default_sink': ['pactl', 'get-default-sink'],
        'power_profile': ['powerprofilesctl', 'get'], 'tlp': ['tlp-stat', '-s'],
        'power_services': ['systemctl', 'is-active', 'tlp', 'tuned', 'tuned-ppd', 'power-profiles-daemon'],
        'tuned_profile': ['tuned-adm', 'active'],
        'power_profile_dbus': ['gdbus', 'call', '--system', '--dest', 'org.freedesktop.UPower.PowerProfiles',
                             '--object-path', '/org/freedesktop/UPower/PowerProfiles', '--method',
                             'org.freedesktop.DBus.Properties.Get', 'org.freedesktop.UPower.PowerProfiles', 'ActiveProfile'],
        'desktop_version': ['gnome-shell', '--version'],
        'display': ['gdbus', 'call', '--session', '--dest', 'org.gnome.Mutter.DisplayConfig',
                    '--object-path', '/org/gnome/Mutter/DisplayConfig', '--method',
                    'org.gnome.Mutter.DisplayConfig.GetCurrentState'],
        'active_jobs': ['ps', '-eo', 'pid,ppid,comm,pcpu,pmem', '--sort=-pcpu'],
        'services': ['systemctl', '--no-pager', '--plain', 'list-units', '--state=running',
                     'dnf*', 'packagekit*', 'rpm-ostree*', 'tlp*', '*power*'],
        'competitors_native': ['sh', '-c', 'command -v strawberry tauon audacious deadbeef || true'],
        'competitors_flatpak': ['flatpak', 'list', '--app', '--columns=application,version,installation'],
    }
    result = dict(timestamp=timestamp(), timezone='Asia/Almaty', python=sys.version,
                  executable=sys.executable, os_release=platform.freedesktop_os_release(),
                  kernel=platform.release(), machine=platform.machine(), packages=versions,
                  session={key: os.environ.get(key) for key in ('DISPLAY', 'WAYLAND_DISPLAY',
                           'XDG_SESSION_TYPE', 'XDG_CURRENT_DESKTOP', 'QT_QPA_PLATFORM')},
                  state=system_state(), probes={key: command(args) for key, args in probes.items()})
    try:
        import liteplayer_native as native
        result['native'] = dict(path=native.__file__, sha256=sha(native.__file__),
                                build_fingerprint=native.prepared_build_fingerprint(),
                                headers_match_runtime=native.headers_match_runtime(),
                                build_mode='existing artifact; build mode/source provenance unverified')
    except (ImportError, OSError, AttributeError) as exc:
        result['native'] = dict(available=False, error=str(exc))
    if busy_seconds:
        total, idle = cpu_ticks()
        time.sleep(busy_seconds)
        end, end_idle = cpu_ticks()
        result['prebatch_busy_pct_machine'] = 100 * (1 - (end_idle-idle)/(end-total)) if end > total else None
    else:
        result['prebatch_busy_pct_machine'] = None
    result['collector_self_check'] = snapshot_tree(os.getpid())
    return result


def invalid_state(before, after):
    reasons = []
    for key in ('governor', 'epp', 'platform_profile'):
        if before.get(key) != after.get(key):
            reasons.append(f'{key} changed')
    # Capacity/power_now naturally change during a battery test; source/status do not.
    sources = lambda state: {k: v for k, v in state.get('power_supply', {}).items()
                             if k.endswith(('/online', '/status', '/type'))}
    if sources(before) != sources(after):
        reasons.append('power source/status changed')
    sensors = dict(after.get('thermal', {}))
    sensors.update({key: value for key, value in after.get('hwmon', {}).items() if key.endswith('_input')})
    for path, value in sensors.items():
        if value is not None:
            try:
                if float(value) >= 85000:
                    reasons.append(f'thermal threshold >=85C: {path}')
            except ValueError:
                reasons.append(f'invalid sensor: {path}')
    for path, value in after.get('thermal_throttle', {}).items():
        old = before.get('thermal_throttle', {}).get(path)
        if value is not None and old is not None and int(value) > int(old):
            reasons.append(f'hardware throttling: {path}')
    return reasons
