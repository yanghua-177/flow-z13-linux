#!/usr/bin/env python3
"""Prepare Linux integration files without activating services."""
import argparse
import os
from pathlib import Path
import pwd
import sys
import flow_platform

ROOT = Path(__file__).resolve().parent


def quote(value, desktop=False):
    value = str(value)
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError('启动路径包含控制字符')
    slash = chr(92)
    special = slash + chr(34) + (chr(36) + chr(96) if desktop else "")
    value = "".join((slash if c in special else "") + c for c in value)
    value = value.replace(slash, slash * 2) if desktop else value.replace("$", "$$")
    return '"' + value.replace('%', '%%') + '"'


def plan(system, thermal, uid, python, config, data, *, xdg_autostart=False, no_peripherals=False):
    def source(name):
        return (ROOT / 'system' / name).read_text()
    if system:
        rule = '71-flow-z13-lightbar.rules'
        rules = source(rule)
        if no_peripherals:
            before, optional = rules.split('# BEGIN OPTIONAL USB PERIPHERALS\n', 1)
            _, after = optional.split('# END OPTIONAL USB PERIPHERALS\n', 1)
            rules = before + after
        yield Path('/etc/udev/rules.d') / rule, rules, 0o644
        if thermal:
            name = 'flow-z13-permissions'
            yield Path('/usr/local/libexec') / name, source(name), 0o755
            unit = name + '.service'
            yield Path('/etc/systemd/system') / unit, source(unit).replace('@UID@', str(uid)), 0o644
        return
    if xdg_autostart and (thermal or no_peripherals):
        raise ValueError('XDG autostart requires the peripheral integration without thermal services')
    entry = ROOT / 'flow-control.py'
    command = ' '.join(quote(arg) for arg in (python, entry))
    desktop = ' '.join(quote(arg, desktop=True) for arg in (python, entry))
    yield data / 'applications/io.local.FlowZ13Control.desktop', f"""[Desktop Entry]
Type=Application
Name=Flow Z13 控制面板
Exec={desktop}{' --no-peripherals' if no_peripherals else ''}
Icon=preferences-system
Categories=Settings;HardwareSettings;
""", 0o644
    if xdg_autostart:
        yield config / 'autostart/flow-z13-peripherals.desktop', f"""[Desktop Entry]
Type=Application
Name=Flow Z13 外设设置恢复
Exec={desktop} --restore-peripherals
Terminal=false
""", 0o644
        return
    names = [] if no_peripherals else ['flow-z13-peripherals.service']
    if thermal:
        names.append('flow-z13-modes.service')
    for name in names:
        yield config / 'systemd/user' / name, source(name).replace('@COMMAND@', command), 0o644


def xdg(key, fallback):
    path = Path(os.environ.get(key, ''))
    return path if path.is_absolute() else Path.home() / fallback


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', action='store_true', help='选择系统集成文件')
    parser.add_argument('--diagnose', action='store_true', help='查询运行环境')
    parser.add_argument('--thermal', action='store_true', help='包含 GZ302EA 散热或权限服务')
    parser.add_argument('--user', help='指定系统权限服务的本地桌面账户')
    target = parser.add_mutually_exclusive_group()
    target.add_argument('--stage', type=Path, help='写入暂存目录')
    target.add_argument('--apply', action='store_true', help='实际安装，默认仅预览')
    parser.add_argument('--xdg-autostart', action='store_true', help='使用桌面自启动恢复外设设置')
    peripherals = parser.add_mutually_exclusive_group()
    peripherals.add_argument('--with-peripherals', dest='no_peripherals', action='store_false', help='包含可选的 ROG USB 外设集成')
    peripherals.add_argument('--no-peripherals', dest='no_peripherals', action='store_true', help='隐藏外设栏并省略其集成文件（默认）')
    parser.set_defaults(no_peripherals=True)
    parser.add_argument('--replace', action='store_true', help='同意覆盖已有的不同版本文件')
    args = parser.parse_args()
    if args.diagnose:
        for key, value in flow_platform.diagnostics().items():
            print(f'{key}={value}')
        return
    if args.apply and (os.geteuid() == 0) != args.root:
        parser.error('系统集成请用管理员账户，用户集成请用普通桌面账户')
    if args.xdg_autostart and (args.root or args.thermal or args.no_peripherals):
        parser.error('--xdg-autostart 仅适用于外设用户集成')
    if args.thermal and not flow_platform.is_gz302ea():
        parser.error('散热预设和 sysfs 权限服务目前仅支持 GZ302EA')
    uid = None
    if args.root and args.thermal:
        try:
            uid = (pwd.getpwnam(args.user).pw_uid if args.user else
                   pwd.getpwuid(int(os.environ.get('SUDO_UID', os.getuid()))).pw_uid)
        except (ValueError, KeyError):
            parser.error('找不到本地桌面账户，请指定 --user')
        if uid <= 0:
            parser.error('请指定普通桌面账户')
    files = [(args.stage / path.relative_to('/') if args.stage else path, content, mode)
             for path, content, mode in plan(args.root, args.thermal, uid,
                 Path(sys.executable).absolute(), xdg('XDG_CONFIG_HOME', '.config'),
                 xdg('XDG_DATA_HOME', '.local/share'), xdg_autostart=args.xdg_autostart,
                 no_peripherals=args.no_peripherals)]
    for path, content, mode in files:
        print(f'{mode:04o} {path}')
        if args.apply or args.stage:
            if path.is_symlink() or (path.exists() and not args.replace and path.read_text() != content):
                parser.error(f'已有文件 {path}，请先核对现有配置')
    if args.apply or args.stage:
        for path, content, mode in files:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            path.chmod(mode)


if __name__ == '__main__':
    main()
