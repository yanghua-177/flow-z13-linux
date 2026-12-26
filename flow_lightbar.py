"""Aura output reports for the ROG Flow Z13 (2025) internal lightbar."""

import json
import re
from pathlib import Path

from PySide6.QtCore import QSettings


EFFECTS = {"static": 0x00, "breathe": 0x01, "cycle": 0x02, "rainbow": 0x03, "strobe": 0x0A}
SPEEDS = {"slow": 0xE1, "normal": 0xEB, "fast": 0xF5}
DEFAULT = ("static", "FF0000", "000000", "normal", 3)


def device():
    for node in Path("/sys/class/hidraw").glob("hidraw*"):
        hid = (node / "device").resolve()
        try:
            properties = (hid / "uevent").read_text().splitlines()
            if "HID_ID=0003:00000B05:000018C6" not in properties:
                continue
            if (hid.parent / "bInterfaceNumber").read_text().strip() != "00":
                continue
            if (hid.parent.parent / "removable").read_text().strip() != "fixed":
                continue
        except FileNotFoundError:
            continue
        return Path("/dev") / node.name
    raise RuntimeError("未检测到背窗灯条")


def reports(effect, primary, secondary, speed, brightness):
    colors = []
    for value in (primary, secondary):
        value = value.removeprefix("#")
        if not re.fullmatch(r"[0-9a-fA-F]{6}", value):
            raise ValueError("颜色请输入六位十六进制值，例如 #FF0000")
        colors.append(bytes.fromhex(value))
    first, second = colors
    if effect not in EFFECTS or speed not in SPEEDS or not 0 <= brightness <= 3:
        raise ValueError("灯效、速度或亮度档位无效")
    enabled = brightness > 0
    # Packet format documented by z13ctl. Address zone 1 on the 18c6 device.
    packets = [
        bytes.fromhex("5d b9"),
        b"]ASUS Tech.Inc.",
        bytes.fromhex("5d 05 20 31 00 1a"),
        bytes.fromhex("5d c0 03 01"),
        bytes((0x5D, 0xBD, 1, 0xFF if enabled else 0, 0x1F if enabled else 0,
               0xFF if enabled else 0, 0xFF if enabled else 0, 0xFF)),
        bytes((0x5D, 0xBA, 0xC5, 0xC4, brightness)),
    ]
    if enabled:
        color_flag = 0xFF if not any(first) else int(effect == "breathe")
        packets.extend((
            bytes((0x5D, 0xB3, 1, EFFECTS[effect], *first, SPEEDS[speed], 0,
                   color_flag, *(second if effect == "breathe" else bytes(3)))),
            bytes.fromhex("5d b5"),
            bytes.fromhex("5d b4"),
        ))
    return [packet.ljust(64, b"\0") for packet in packets]


def apply(settings):
    packets = reports(*settings)
    try:
        with device().open("wb", buffering=0) as handle:
            for packet in packets:
                if handle.write(packet) != len(packet):
                    raise OSError("背窗灯条未收到完整的控制指令")
    except PermissionError as error:
        raise RuntimeError("当前桌面会话没有背窗灯条写入权限") from error


def preferences():
    return QSettings("Flow Z13", "Rear Lightbar")


def saved_effect():
    value = preferences().value("effect")
    return json.loads(value) if value else None


def save_effect(settings):
    store = preferences()
    store.setValue("effect", json.dumps(settings))
    store.sync()
    if store.status() != QSettings.Status.NoError:
        raise RuntimeError("灯效已发送，保存设置失败")
