"""Linux interfaces for the connected ROG peripherals."""

from pathlib import Path
import shutil
import subprocess
import os
import re
import time
import json
import sys
import fcntl
import ctypes
from PySide6.QtCore import QSettings

ARION = "1932"
CETRA = "1ad3"
FALCHION = "1b7e"

HEADSET_REPORT = 0xCC
KEYBOARD_REPORT = 0x00


def _hidraw_devices(product, descriptor_marker=None):
    wanted = f"HID_ID=0003:00000B05:0000{product.upper()}"
    for node in Path("/sys/class/hidraw").glob("hidraw*"):
        device = (node / "device").resolve()
        try:
            if wanted not in (device / "uevent").read_text().splitlines():
                continue
            descriptor = (device / "report_descriptor").read_bytes()
            if descriptor_marker and descriptor_marker not in descriptor:
                continue
        except OSError:
            continue
        yield Path("/dev") / node.name


def _hidraw_write(product, packet, descriptor_marker=None):
    payload = bytes(packet)
    if len(payload) < 65:
        payload += bytes(65 - len(payload))
    for path in _hidraw_devices(product, descriptor_marker):
        try:
            with path.open("wb", buffering=0) as handle:
                handle.write(payload)
            return path
        except (PermissionError, OSError):
            continue
    raise RuntimeError(f"未找到可写的 ASUS HID 接口（PID {product}）")


def _headset_packet(*data):
    return bytes((HEADSET_REPORT, *data))


def cetra_set_anc(mode, adaptive=False, level=0):
    if mode not in (0, 1, 2):
        raise ValueError("ANC 模式无效")
    _hidraw_write(CETRA, _headset_packet(0x41, 0x08, 0, 0, mode), b"\x85\xcc")
    if mode == 1:
        _hidraw_write(CETRA, _headset_packet(0x41, 0x0D, 0, 0, int(adaptive)), b"\x85\xcc")
        _hidraw_write(CETRA, _headset_packet(0x41, 0x0C, 0, 0, max(0, min(100, level))), b"\x85\xcc")


def cetra_set_eq(enabled, gains):
    gains = [max(0, min(100, int(value))) for value in gains]
    if len(gains) != 10:
        raise ValueError("Cetra EQ 需要十个频段")
    marker = b"\x85\xcc"
    _hidraw_write(CETRA, _headset_packet(0x41, 0x03, 0, 0, int(enabled)), marker)
    if enabled:
        time.sleep(0.1)
        _hidraw_write(CETRA, _headset_packet(0x41, 0x04, 0, 0, *gains), marker)
        for band, gain in enumerate(gains):
            _hidraw_write(CETRA, _headset_packet(0x41, 0x06, 0, 0, band, gain), marker)


def _keyboard_packet(mode, color, speed=30, brightness=100):
    red, green, blue = color
    packet = bytearray(65)
    packet[0:10] = bytes((KEYBOARD_REPORT, 0x51, 0x2C, mode, 0, speed,
                          max(0, min(100, brightness)), 0, 0, 2))
    packet[10:13] = bytes((red, green, blue))
    return packet


def falchion_set_lighting(mode, color, speed=30, brightness=100):
    modes = {"static": 0, "breathe": 1, "wave": 2, "rainbow": 3, "strobe": 10}
    if mode not in modes:
        raise ValueError("键盘灯效模式无效")
    rgb = tuple(max(0, min(255, int(value))) for value in color)
    _hidraw_write(FALCHION, _keyboard_packet(modes[mode], rgb, speed, brightness), b"\x06\x00\xff")


class _SgIoHdr(ctypes.Structure):
    _fields_ = [("interface_id", ctypes.c_int32), ("dxfer_direction", ctypes.c_int32), ("cmd_len", ctypes.c_uint8), ("mx_sb_len", ctypes.c_uint8), ("iovec_count", ctypes.c_uint16), ("dxfer_len", ctypes.c_uint32), ("dxferp", ctypes.c_void_p), ("cmdp", ctypes.c_void_p), ("sbp", ctypes.c_void_p), ("timeout", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("pack_id", ctypes.c_int32), ("usr_ptr", ctypes.c_void_p), ("status", ctypes.c_uint8), ("masked_status", ctypes.c_uint8), ("msg_status", ctypes.c_uint8), ("sb_len_wr", ctypes.c_uint8), ("host_status", ctypes.c_uint16), ("driver_status", ctypes.c_uint16), ("resid", ctypes.c_int32), ("duration", ctypes.c_uint32), ("info", ctypes.c_uint32)]


def _arion_sg_path(disk):
    if arion_bridge(disk) is None:
        raise RuntimeError("所选磁盘不是支持的 ROG Strix Arion USB 设备")
    device = Path('/sys/class/block') / Path(disk).name / 'device'
    if tuple((device / name).read_text().strip() for name in ('vendor', 'model')) != ('ROG', 'ESD-S1CL'):
        raise RuntimeError('所选磁盘的 SCSI 型号与支持的 Arion 不符')
    nodes = sorted((device / 'scsi_generic').glob('sg*'))
    if not nodes:
        raise RuntimeError("找不到 Arion 的 SCSI 通道")
    return Path("/dev") / nodes[0].name


def _arion_write_register(sg_path, register, data=b""):
    data = bytes(data)
    cdb = (ctypes.c_ubyte * 16)()
    cdb[0:5] = (0xEC, 0x41, 0x53, register >> 8, register & 0xFF)
    cdb[13] = len(data)
    payload = (ctypes.c_ubyte * max(1, len(data)))(*data) if data else (ctypes.c_ubyte * 1)()
    sense = (ctypes.c_ubyte * 32)()
    header = _SgIoHdr(ord("S"), -2 if data else -4, 16, 32, 0, len(data), ctypes.addressof(payload), ctypes.addressof(cdb), ctypes.addressof(sense), 5000, 0, 0, 0)
    fd = os.open(sg_path, os.O_RDWR | os.O_NONBLOCK)
    try:
        fcntl.ioctl(fd, 0x2285, header)
    finally:
        os.close(fd)
    if header.status != 0 or header.host_status != 0 or header.driver_status != 0:
        raise RuntimeError(f"Arion SCSI 寄存器 0x{register:04X} 写入失败")


def arion_set_lighting(disk, mode, color, speed="normal", brightness=100):
    modes = {"static": 1, "cycle": 4, "rainbow": 5, "off": 0}
    speeds = {"slow": 4, "normal": 2, "fast": 0}
    if mode not in modes or speed not in speeds:
        raise ValueError("硬盘盒灯效模式或速度无效")
    level = max(0, min(100, int(brightness)))
    red, green, blue = (max(0, min(255, int(value))) for value in color)
    colors = bytes((red * level // 100, blue * level // 100, green * level // 100) * 4)
    sg_path = _arion_sg_path(disk)
    for register, data in ((0x8160, colors), (0x8020, b"\0"), (0x8021, bytes((modes[mode],))), (0x8022, bytes((speeds[speed],))), (0x8023, b"\0"), (0x80A0, b"\1")):
        _arion_write_register(sg_path, register, data)


def peripheral_preferences():
    return QSettings("Flow Z13", "Peripherals")


def saved_peripherals(with_defaults=True):
    defaults = {"anc_mode": 0, "anc_adaptive": False, "anc_level": 0,
                "eq_enabled": False, "eq_gains": [50] * 10,
                "keyboard_mode": "static", "keyboard_color": [0, 174, 239],
                "keyboard_speed": 30, "keyboard_brightness": 100}
    store = peripheral_preferences()
    raw = store.value("settings")
    baseline = defaults if with_defaults else {}
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return baseline
    return {**baseline, **data} if isinstance(data, dict) else baseline


def save_peripherals(settings):
    store = peripheral_preferences()
    store.setValue("settings", json.dumps(settings))
    store.sync()


def restore_peripherals():
    settings = saved_peripherals(with_defaults=False)
    def restore(device, callback, *args):
        try:
            callback(*args)
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            print(f"{device} 恢复失败：{error}", file=sys.stderr)

    if connected(CETRA):
        if "anc_mode" in settings:
            restore("Cetra ANC", cetra_set_anc, settings["anc_mode"],
                    settings.get("anc_adaptive", False), settings.get("anc_level", 0))
        if "eq_enabled" in settings:
            restore("Cetra EQ", cetra_set_eq, settings["eq_enabled"], settings.get("eq_gains", [50] * 10))
    if "keyboard_mode" in settings and connected(FALCHION):
        restore("Falchion RGB", falchion_set_lighting, settings["keyboard_mode"],
                settings.get("keyboard_color", [0, 174, 239]), settings.get("keyboard_speed", 30),
                settings.get("keyboard_brightness", 100))
    if "arion_mode" in settings:
        for disk in sorted(Path("/sys/class/block").glob("*")):
            if (disk / "partition").exists() or arion_bridge(disk) is None:
                continue
            restore("Arion RGB", arion_set_lighting, Path("/dev") / disk.name,
                    settings["arion_mode"], settings.get("arion_color", [0, 174, 239]),
                    settings.get("arion_speed", "normal"), settings.get("arion_brightness", 100))
            break


def available(program):
    return shutil.which(program) is not None


def open_external(program, *args):
    path = shutil.which(program)
    if not path:
        raise RuntimeError(f"未安装 {program}，无法从控制面板打开")
    subprocess.Popen((path, *args), start_new_session=True)


def openrgb_available():
    return available("openrgb")


def openrgb_devices():
    if not openrgb_available():
        return []
    result = subprocess.run(("openrgb", "--list-devices"), capture_output=True,
                            text=True, timeout=10)
    devices = []
    for line in result.stdout.splitlines():
        # OpenRGB prints entries such as "0: ROG Falchion Ace HFX".
        if " : " in line:
            index, name = line.split(" : ", 1)
        elif ". " in line and line.split(". ", 1)[0].isdigit():
            index, name = line.split(". ", 1)
        else:
            continue
        if index.strip().isdigit():
            devices.append((int(index.strip()), name.strip()))
    return devices


def set_openrgb(device_index, mode, color):
    if not openrgb_available():
        raise RuntimeError("未安装 OpenRGB")
    color = color.removeprefix("#").upper()
    if len(color) != 6 or any(char not in "0123456789ABCDEF" for char in color):
        raise ValueError("颜色请输入六位十六进制值，例如 #00AEEF")
    result = subprocess.run(("openrgb", "--device", str(device_index),
                             "--mode", mode, "--color", color),
                            capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "OpenRGB 应用灯效失败")


def easyeffects_available():
    return available("easyeffects")


def hardware_control_summary():
    """Describe controls exposed by the current kernel/userspace stack.

    ASUS's Cetra/Falchion/Arion vendor reports are not a stable Linux API.
    Keep this as an explicit capability check instead of sending undocumented
    HID packets to hardware.
    """
    return {
        "cetra_anc": False,
        "cetra_eq": easyeffects_available(),
        "arion_rgb": openrgb_available(),
        "falchion_rgb": openrgb_available(),
        "falchion_travel": False,
        "falchion_rapid_trigger": False,
    }


def usb_id(device):
    try:
        return tuple((device / name).read_text().strip()
                     for name in ("idVendor", "idProduct"))
    except FileNotFoundError:
        return None


def connected(product):
    return any(usb_id(device) == ("0b05", product)
               for device in Path("/sys/bus/usb/devices").glob("*"))


def arion_bridge(disk):
    block = Path("/sys/class/block") / Path(disk).name
    if not block.exists():
        return None
    return next((parent for parent in block.resolve().parents
                 if usb_id(parent) == ("0b05", ARION)), None)


def cetra_endpoint(endpoints):
    return next((node for node in endpoints
                 if node["properties"].get("device.vendor.id") == "0x0b05"
                 and node["properties"].get("device.product.id") == f"0x{CETRA}"
                 and not node["name"].endswith(".monitor")), None)
