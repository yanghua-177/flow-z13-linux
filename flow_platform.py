"""Small distribution and desktop adapters used by the Linux control panel."""

from pathlib import Path
import os
import shutil
import subprocess


def os_release():
    values = {}
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            key, _, value = line.partition("=")
            values[key] = value.strip().strip('"')
    except OSError:
        pass
    return values


def distribution():
    values = os_release()
    return values.get("ID", "unknown"), values.get("PRETTY_NAME", "Linux")


def desktop():
    value = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if "kde" in value or os.environ.get("KDE_FULL_SESSION"):
        return "kde"
    if "gnome" in value:
        return "gnome"
    return value.split(":", 1)[0] or "unknown"


def init_system():
    return "systemd" if Path("/run/systemd/system").is_dir() else "other"


def user_id():
    return os.getuid()


def keyboard_settings_command():
    if desktop() == "kde" and shutil.which("kcmshell6"):
        return ("kcmshell6", "kcm_keyboard")
    if desktop() == "kde" and shutil.which("kcmshell5"):
        return ("kcmshell5", "kcm_keyboard")
    if desktop() == "gnome" and shutil.which("gnome-control-center"):
        return ("gnome-control-center", "keyboard")
    return None


def diagnostics():
    distro, pretty = distribution()
    return {
        "distribution": distro,
        "distribution_name": pretty,
        "desktop": desktop(),
        "init": init_system(),
        "uid": user_id(),
        "gz302ea": is_gz302ea(),
        "python": shutil.which("python3") or "unavailable",
        "systemctl": shutil.which("systemctl") or "unavailable",
        **{name: shutil.which(name) or "unavailable" for name in
           ("udevadm", "busctl", "kscreen-doctor", "wpctl", "pactl", "lsblk", "udisksctl", "pkexec")},
    }


def is_gz302ea():
    try:
        return Path('/sys/class/dmi/id/product_name').read_text().strip().startswith('ROG Flow Z13 GZ302EA')
    except OSError:
        return False


POWER_PROFILE_ENDPOINTS = (
    ('org.freedesktop.UPower.PowerProfiles', '/org/freedesktop/UPower/PowerProfiles'),
    ('net.hadess.PowerProfiles', '/net/hadess/PowerProfiles'),
)


def power_profiles_endpoint(call):
    for service, path in POWER_PROFILE_ENDPOINTS:
        try:
            call('get-property', service, path, service, 'ActiveProfile')
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            continue
        return service, path
    raise RuntimeError('未找到可用的 Power Profiles 服务。请检查 power-profiles-daemon 或 tuned-ppd。')
