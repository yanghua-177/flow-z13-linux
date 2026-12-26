#!/usr/bin/env python3
"""Linux controls for the ROG Flow Z13 and supported peripherals."""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from PySide6.QtCore import QLockFile, QStandardPaths, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QMainWindow, QPushButton, QScrollArea, QSpinBox, QTabWidget,
    QVBoxLayout, QWidget,
)


import flow_lightbar
import flow_peripherals
import flow_platform


TITLE = "Flow Z13 控制面板"
SYS = Path("/sys/class")
BATTERY = SYS / "power_supply/BAT0"
CHARGE_LIMIT = BATTERY / "charge_control_end_threshold"
ARMOURY = SYS / "firmware-attributes/asus-armoury/attributes"
PLATFORM_PROFILE = Path("/sys/firmware/acpi/platform_profile")
UPOWER = "org.freedesktop.UPower"
KEYBOARD_PATH = "/org/freedesktop/UPower/KbdBacklight"
KEYBOARD = f"{UPOWER}.KbdBacklight"
PROFILE_LABELS = {
    "power-saver": "省电",
    "balanced": "平衡",
    "performance": "性能",
}
PPT_LABELS = {
    "ppt_pl1_spl": "PL1 · 持续功耗",
    "ppt_pl2_sppt": "PL2 · 短时功耗",
    "ppt_pl3_fppt": "PL3 · 瞬时功耗",
}


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"{args[0]} 执行失败")
    return result.stdout.strip()


def bus(action, service, path, interface, *args):
    output = command("busctl", "--system", "--json=short", action, service, path,
                     interface, *args)
    return json.loads(output)["data"] if output else None


def profile(action, *args):
    service, path = flow_platform.power_profiles_endpoint(bus)
    return bus(action, service, path, service, *args)


def keyboard(method, *args):
    result = bus("call", UPOWER, KEYBOARD_PATH, KEYBOARD, method, *args)
    return result[0] if result else None


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return "不可用"


def write_checked(path, value, expected=None):
    path.write_text(f"{value}\n")
    if read(path) != str(value if expected is None else expected):
        raise RuntimeError(f"{path.name} 写入后读回的值与预期不同")


def power_context():
    adapters = sorted((SYS / "power_supply").glob("*/online"))
    return read(PLATFORM_PROFILE), tuple((path, read(path)) for path in adapters)


def temperatures_and_fans():
    values = {}
    for hwmon in sorted((SYS / "hwmon").glob("hwmon*")):
        name = read(hwmon / "name")
        if name == "amdgpu" and read(hwmon / "power1_label") == "PPT":
            power = read(hwmon / "power1_average")
            if power.isdecimal():
                values["封装功耗 · PPT"] = f"{int(power) / 1e6:.1f} W"
        if name in ("k10temp", "amdgpu"):
            processor = "CPU" if name == "k10temp" else "GPU"
            temperature = read(hwmon / "temp1_input")
            if temperature.lstrip("-").isdigit():
                values[f"{processor} 温度"] = f"{int(temperature) / 1000:.1f} °C"
        if name == "asus":
            for sensor in sorted(hwmon.glob("fan*_input")):
                fan = read(sensor.with_name(sensor.name.replace("_input", "_label")))
                title = {"cpu_fan": "CPU 风扇", "gpu_fan": "GPU 风扇"}.get(fan, fan)
                values[title] = f"{read(sensor)} RPM"
    return values


def status():
    values = {
        "固件性能模式": read(PLATFORM_PROFILE),
        "电池电量": f"{read(BATTERY / 'capacity')} %",
        "电池充电上限": f"{read(CHARGE_LIMIT)} %",
    }
    values.update(temperatures_and_fans())
    return "\n".join(f"{name}  {value}" for name, value in values.items())


def fan_curve_device():
    return next((path for path in (SYS / "hwmon").glob("hwmon*")
                 if read(path / "name") == "asus_custom_fan_curve"), None)


def fan_snapshot(channel):
    device = fan_curve_device()
    if device is None:
        raise RuntimeError("系统未提供 ASUS 风扇曲线接口")
    enable = device / f"pwm{channel}_enable"
    nodes = [device / f"pwm{channel}_auto_point{i}_{kind}"
             for i in range(1, 9) for kind in ("temp", "pwm")]
    return enable, nodes, read(enable), [int(read(node)) for node in nodes]


def validate_curve(points):
    temperatures, speeds = points[::2], points[1::2]
    if any(not 20 <= temp <= 100 for temp in temperatures):
        raise ValueError("温度须在 20–100 °C")
    if any(not 0 <= speed <= 255 for speed in speeds):
        raise ValueError("PWM 须在 0–255")
    if any(a >= b for a, b in zip(temperatures, temperatures[1:])):
        raise ValueError("温度必须逐点升高")
    if any(a > b for a, b in zip(speeds, speeds[1:])):
        raise ValueError("PWM 不能随温度升高而降低")


def apply_fan_curve(enable, nodes, original, points):
    changed = []
    try:
        for path, before, after in zip(nodes, original, points):
            if before != after:
                changed.append((path, before))
                write_checked(path, after)
        write_checked(enable, 1)
    except (OSError, RuntimeError) as error:
        try:
            write_checked(enable, 2)
            for path, before in changed:
                write_checked(path, before)
        except (OSError, RuntimeError) as reset_error:
            raise RuntimeError(f"应用曲线失败，恢复操作也失败：{reset_error}") from error
        raise RuntimeError(f"应用曲线失败，已切回固件自动调速：{error}") from error


# Temperatures are in °C, fan targets are percentages.
THERMAL_PRESETS = {
    "power-saver": ("quiet", (15, 15, 18), None),
    "balanced": ("balanced", (42, 46, 52), (1, 8, 14, 19, 27, 37, 60, 100)),
    "performance": ("performance", (52, 55, 60), (2, 10, 16, 24, 33, 45, 68, 100)),
}
CURVE_TEMPS = (45, 52, 58, 63, 69, 75, 82, 89)
AC_ONLINE = SYS / "power_supply/AC0/online"


WMI = Path("/sys/devices/platform/asus-nb-wmi")


def ppt_settings(key, quiet):
    attr = ARMOURY / key
    if quiet and flow_platform.is_gz302ea():
        # These two drivers cache their own writes. Read from the same one we use.
        path = WMI / ("ppt_fppt" if key == "ppt_pl3_fppt" else key)
        default = dict(zip(PPT_LABELS, THERMAL_PRESETS["power-saver"][1]))[key]
        return path, 15, int(read(attr / "max_value")), 1, default
    return (attr / "current_value", *(int(read(attr / field)) for field in
            ("min_value", "max_value", "scalar_increment", "default_value")))


def preset_available(mode, online):
    return (flow_platform.is_gz302ea() and mode in THERMAL_PRESETS
            and (online == "1" or (mode == "power-saver" and online == "0")))


def apply_preset(mode):
    firmware, limits, speeds = THERMAL_PRESETS[mode]

    def check_mode():
        if not preset_available(mode, read(AC_ONLINE)) or read(PLATFORM_PROFILE) != firmware:
            raise RuntimeError("供电或固件模式发生变化，请重新选择模式")

    check_mode()
    fans = [fan_snapshot(channel) for channel in (1, 2)]
    targets = []
    for key, watts in zip(PPT_LABELS, limits):
        path, low, high, step, _ = ppt_settings(key, mode == "power-saver")
        if not low <= watts <= high or (watts - low) % step:
            raise ValueError(f"{key} 超出当前驱动范围")
        targets.append((path, watts))
    try:
        for index, (enable, nodes, _, original) in enumerate(fans):
            if speeds is None:
                check_mode()
                write_checked(enable, 2)
                continue
            points = []
            for temperature, speed in zip(CURVE_TEMPS, speeds):
                percent = min(100, speed + (2 if index and temperature >= 58 else 0))
                points.extend((temperature, (percent * 255 + 99) // 100))
            validate_curve(points)
            check_mode()
            apply_fan_curve(enable, nodes, original, points)
        # Firmware can reset the limits while leaving cached sysfs values intact.
        for path, watts in targets:
            check_mode()
            write_checked(path, watts)
        check_mode()
        expected = "2" if speeds is None else "1"
        if any(read(fan[0]) != expected for fan in fans):
            raise RuntimeError("固件未保留风扇策略")
    except (OSError, RuntimeError, ValueError) as error:
        failures = []
        for enable, *_ in fans:
            try:
                write_checked(enable, 2)
            except (OSError, RuntimeError) as recovery:
                failures.append(str(recovery))
        if failures:
            raise RuntimeError(f"{error}，恢复自动调速失败：{failures}") from error
        raise RuntimeError(f"{error}，已切回固件自动调速，请核对功耗上限") from error


def watch_modes():
    """Apply once on login, AC reconnect, resume or a firmware profile change."""
    if not flow_platform.is_gz302ea():
        raise RuntimeError("自动散热预设仅适用于 GZ302EA")
    by_firmware = {values[0]: mode for mode, values in THERMAL_PRESETS.items()}
    previous = None
    last_poll = 0
    while True:
        now = time.clock_gettime(time.CLOCK_BOOTTIME)
        resumed = now - last_poll > 6
        last_poll = now
        current = (read(AC_ONLINE), read(PLATFORM_PROFILE))
        if resumed or current != previous:
            time.sleep(1)
            if current != (read(AC_ONLINE), read(PLATFORM_PROFILE)):
                continue
            online, firmware = current
            mode = by_firmware.get(firmware)
            if preset_available(mode, online):
                try:
                    apply_preset(mode)
                    print(f"已应用散热策略：{mode}", flush=True)
                except ERRORS as error:
                    print(f"无法应用 {mode}：{error}", file=sys.stderr)
            elif online == "0" and (resumed or (previous and previous[0] == "1")):
                for channel in (1, 2):
                    try:
                        enable, _, active, _ = fan_snapshot(channel)
                        if active == "1":
                            write_checked(enable, 2)
                    except ERRORS as error:
                        print(f"自动调速恢复失败：{error}", file=sys.stderr)
            previous = current
        time.sleep(1)


def internal_panel():
    config = json.loads(command("kscreen-doctor", "--json"))
    panel = next((output for output in config["outputs"]
                  if output["enabled"] and output["connected"]
                  and output["name"].startswith("eDP-")), None)
    if panel is None:
        raise RuntimeError("找不到正在使用的内屏")
    return panel


PAGES = (
    ("概览", "overview_page"),
    ("性能模式", "power_page"),
    ("电池", "battery_page"),
    ("屏幕", "display_page"),
    ("显存分配", "graphics_memory_page"),
    ("键盘背光", "keyboard_page"),
    ("背窗灯效", "lightbar_page"),
    ("风扇曲线", "fan_page"),
    ("PPT 功耗上限", "ppt_page"),
    ("开机音效", "boot_page"),
    ("外设", "peripherals_page"),
)
ERRORS = (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired)
DISPLAY_ERRORS = ERRORS + (KeyError, TypeError)
STYLES = """
QWidget#sidebar { background: palette(window); border-right: 1px solid palette(mid); }
QLabel#brand, QLabel#pageTitle { font-weight: 700; }
QLabel#brand { font-size: 21px; }
QLabel#pageTitle { font-size: 27px; }
QLabel#sectionTitle { font-size: 16px; font-weight: 600; }
QLabel#metric { font-size: 24px; font-weight: 600; }
QListWidget { background: transparent; border: none; outline: none; }
QListWidget::item { padding: 10px 12px; margin-bottom: 4px; border-radius: 6px; }
QListWidget::item:selected {
    color: palette(highlighted-text); background: palette(highlight);
}
QFrame[card="true"] {
    background: palette(base); border: 1px solid palette(mid); border-radius: 8px;
}
QPushButton { padding: 5px 12px; min-height: 21px; }
QComboBox, QSpinBox { min-height: 28px; }
"""


def label(text, name=None):
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(True)
    if name:
        widget.setObjectName(name)
    return widget


def spin(minimum, maximum, current, suffix="", step=1):
    control = QSpinBox()
    control.setRange(minimum, maximum)
    control.setSingleStep(step)
    control.setValue(current)
    control.setSuffix(suffix)
    return control


def combo(items, current):
    control = QComboBox()
    for value, title in items:
        control.addItem(title, value)
    control.setCurrentIndex(control.findData(current))
    return control


class Panel(QMainWindow):
    def __init__(self, *, show_peripherals=True):
        super().__init__()
        self.pages = tuple(page for page in PAGES
                           if show_peripherals or page[1] != "peripherals_page")
        self.setWindowTitle(TITLE)
        self.resize(952, 676)
        self.setMinimumSize(650, 460)
        self.setStyleSheet(STYLES)
        central = QWidget()
        self.setCentralWidget(central)
        layout = QHBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        sidebar = QWidget(objectName="sidebar")
        sidebar.setFixedWidth(200)
        left = QVBoxLayout(sidebar)
        left.setContentsMargins(18, 24, 18, 20)
        left.setSpacing(16)
        left.addWidget(label("Flow Z13", "brand"))
        self.navigation = QListWidget()
        self.navigation.setAccessibleName("设置分类")
        for title, _ in self.pages:
            self.navigation.addItem(title)
        left.addWidget(self.navigation, 1)
        self.sidebar_status = label("")
        left.addWidget(self.sidebar_status)
        layout.addWidget(sidebar)

        right = QVBoxLayout()
        right.setContentsMargins(26, 22, 26, 16)
        right.setSpacing(16)
        layout.addLayout(right, 1)
        header = QHBoxLayout()
        self.title = label("", "pageTitle")
        header.addWidget(self.title, 1)
        refresh = QPushButton("读取当前值")
        refresh.clicked.connect(lambda: self.show_page(self.navigation.currentRow()))
        header.addWidget(refresh)
        right.addLayout(header)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        right.addWidget(self.scroll, 1)
        self.feedback = label("")
        self.feedback.setMinimumHeight(26)
        self.feedback.setAccessibleName("设置结果")
        right.addWidget(self.feedback)

        self.navigation.currentRowChanged.connect(self.show_page)
        self.navigation.setCurrentRow(0)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_status)
        self.timer.start(2500)
        self.update_status()

    def show_page(self, index):
        if index < 0:
            return
        title, page = self.pages[index]
        self.title.setText(title)
        self.feedback.clear()
        content = QWidget()
        self.body = QVBoxLayout(content)
        self.body.setContentsMargins(0, 2, 6, 2)
        self.body.setSpacing(12)
        self.scroll.setWidget(content)
        try:
            getattr(self, page)()
        except ERRORS as error:
            self.body.addWidget(label(f"无法读取设置 · {error}"))
        self.body.addStretch()

    def update_status(self):
        capacity = read(BATTERY / "capacity")
        mode = read(PLATFORM_PROFILE)
        mode = {"quiet": "安静", "low-power": "省电", "balanced": "平衡",
                "performance": "性能"}.get(mode, mode)
        self.sidebar_status.setText(f"电量 {capacity}%  ·  {mode}")
        if self.navigation.currentRow() == 0:
            values = temperatures_and_fans()
            values["电池电量"] = f"{capacity} %"
            values["充电上限"] = f"{read(CHARGE_LIMIT)} %"
            for title, widget in self.metrics.items():
                widget.setText(values.get(title, "不可用"))

    def card(self, title, detail=None):
        frame = QFrame()
        frame.setProperty("card", True)
        card = QVBoxLayout(frame)
        card.setContentsMargins(16, 14, 16, 14)
        card.setSpacing(10)
        card.addWidget(label(title, "sectionTitle"))
        if detail:
            card.addWidget(label(detail))
        self.body.addWidget(frame)
        return card

    def act(self, callback):
        try:
            callback()
            self.update_status()
            self.feedback.setText("已应用")
        except ERRORS as error:
            self.feedback.setText(f"设置未应用 · {error}")

    def field(self, card, widget, callback, *, auxiliary=None):
        row = QHBoxLayout()
        widget.setMinimumWidth(130)
        row.addWidget(widget)
        if auxiliary:
            title, handler = auxiliary
            button = QPushButton(title)
            button.clicked.connect(handler)
            row.addWidget(button)
        row.addStretch()
        apply = QPushButton("应用")
        apply.clicked.connect(lambda: self.act(callback))
        row.addWidget(apply)
        card.addLayout(row)

    def overview_page(self):
        self.metrics = {}
        grid = QGridLayout()
        grid.setSpacing(12)
        for index, title in enumerate(("CPU 温度", "GPU 温度", "CPU 风扇", "GPU 风扇",
                                       "电池电量", "充电上限", "封装功耗 · PPT")):
            frame = QFrame()
            frame.setProperty("card", True)
            metric = QVBoxLayout(frame)
            metric.setContentsMargins(16, 14, 16, 14)
            metric.addWidget(label(title))
            self.metrics[title] = label("", "metric")
            metric.addWidget(self.metrics[title])
            grid.addWidget(frame, index // 2, index % 2, 1, 2 if index == 6 else 1)
        self.body.addLayout(grid)
        self.update_status()

    def power_page(self):
        active = profile("get-property", "ActiveProfile")
        available = profile("get-property", "Profiles")
        names = [item["Profile"]["data"] for item in available]
        control = combo([(name, PROFILE_LABELS.get(name, name)) for name in names], active)
        control.setAccessibleName("系统电源模式")
        card = self.card("系统电源模式")
        summary = label("")

        def describe():
            preset = THERMAL_PRESETS.get(control.currentData())
            if preset_available(control.currentData(), read(AC_ONLINE)):
                _, limits, speeds = preset
                cooling = "固件自动调速" if speeds is None else "双风扇联动"
                summary.setText(f"功耗目标    PL1  {limits[0]} W     PL2  {limits[1]} W"
                                f"     PL3  {limits[2]} W    ·    {cooling}")
            else:
                summary.setText("使用系统电源策略")

        control.currentIndexChanged.connect(describe)
        describe()
        card.addWidget(summary)

        def apply():
            selected = control.currentData()
            if selected not in names:
                raise ValueError("请选择电源模式")
            if selected != profile("get-property", "ActiveProfile"):
                profile("set-property", "ActiveProfile", "s", selected)
                if profile("get-property", "ActiveProfile") != selected:
                    raise RuntimeError("系统返回的模式与所选模式不同")
            elif preset_available(selected, read(AC_ONLINE)):
                apply_preset(selected)
            describe()

        self.field(card, control, apply)
        if not flow_platform.is_gz302ea():
            return
        details = self.card("散热策略")
        details.addWidget(label("省电模式在插电和电池下均启用，其他预设仅在插电时启用。"
                                "重新应用当前模式可恢复该档预设。"))
        for mode, (_, limits, speeds) in THERMAL_PRESETS.items():
            cooling = "固件自动调速" if speeds is None else f"75 °C 时 CPU 风扇目标 {speeds[5]}%"
            details.addWidget(label(f"{PROFILE_LABELS[mode]}    持续 {limits[0]} W"
                                    f"    ·    {cooling}"))

    def battery_page(self):
        current = int(read(CHARGE_LIMIT))
        control = spin(1, 100, current, " %")
        control.setAccessibleName("充电上限")

        def apply():
            if read(CHARGE_LIMIT) != str(control.value()):
                write_checked(CHARGE_LIMIT, control.value())

        self.field(self.card("充电上限"), control, apply)
        details = self.card("电池健康与功率")
        full = int(read(BATTERY / "energy_full"))
        design = int(read(BATTERY / "energy_full_design"))
        power = int(read(BATTERY / "power_now"))
        state = read(BATTERY / "status")
        labels = {"Charging": "充电中", "Discharging": "放电中",
                  "Not charging": "未充电", "Full": "已充满"}
        health = f"{full / design:.1%}" if design else "不可用"
        grid = QGridLayout()
        grid.setVerticalSpacing(10)
        for row, (name, value) in enumerate((
            ("状态", labels.get(state, state)),
            ("电池健康度", health),
            ("满充容量 / 设计容量", f"{full / 1e6:.2f} / {design / 1e6:.2f} Wh"),
            ("充放电功率", f"{power / 1e6:.2f} W"),
            ("循环次数", read(BATTERY / "cycle_count")),
        )):
            grid.addWidget(label(name), row, 0)
            grid.addWidget(label(value), row, 1)
        details.addLayout(grid)

    def display_page(self):
        if flow_platform.desktop() == "kde":
            try:
                self.kde_display_controls()
            except DISPLAY_ERRORS as error:
                self.card("内屏显示").addWidget(label(f"无法读取 KDE 显示设置：{error}"))
        else:
            self.card("内屏显示").addWidget(label("请在桌面环境的显示设置中调节亮度和刷新率。"))
        if (ARMOURY / "panel_overdrive/current_value").exists():
            self.firmware_toggle("panel_overdrive", "面板 Overdrive")
        else:
            self.card("面板 Overdrive").addWidget(label("当前驱动未提供该固件接口。"))

    def kde_display_controls(self):
        panel = internal_panel()
        name = panel["name"]
        brightness = spin(10, 100, round(panel["brightness"] * 100), " %")
        brightness.setAccessibleName("内屏亮度")

        def apply_brightness():
            latest = internal_panel()
            if latest["name"] != name:
                raise RuntimeError("内屏配置已变化，请读取当前值")
            if round(latest["brightness"] * 100) != brightness.value():
                command("kscreen-doctor", f"output.{name}.brightness.{brightness.value()}")
                if round(internal_panel()["brightness"] * 100) != brightness.value():
                    raise RuntimeError("读取到的亮度与输入值不同")

        self.field(self.card("内屏亮度"), brightness, apply_brightness)
        active = panel["currentModeId"]
        current = next((m for m in panel["modes"] if m["id"] == active), None)
        if current is None:
            raise RuntimeError("无法读取当前内屏分辨率")
        modes = sorted((m for m in panel["modes"] if m["size"] == current["size"]),
                       key=lambda m: m["refreshRate"])
        refresh = combo([(m["id"], f'{m["refreshRate"]:g} Hz') for m in modes], active)
        refresh.setAccessibleName("内屏刷新率")

        def apply_refresh():
            latest = internal_panel()
            selected = refresh.currentData()
            latest_mode = next((m for m in latest["modes"]
                                if m["id"] == latest["currentModeId"]), None)
            if (latest["name"] != name or latest_mode is None
                    or not any(m["id"] == selected and m["size"] == latest_mode["size"]
                               for m in latest["modes"])):
                raise RuntimeError("内屏配置已变化，请读取当前值")
            if selected != latest_mode["id"]:
                command("kscreen-doctor", f"output.{name}.mode.{selected}")
                if internal_panel()["currentModeId"] != selected:
                    raise RuntimeError("读取到的刷新率与所选刷新率不同")

        self.field(self.card("内屏刷新率"), refresh, apply_refresh)

    def graphics_memory_page(self):
        devices = sorted((SYS / "drm").glob("card[0-9]*/device/mem_info_vram_total"))
        if not devices:
            raise RuntimeError("未找到显存统计接口")
        vram = next((node for node in devices if (node.parent / "uma/carveout").exists()),
                    devices[0])
        gpu = vram.resolve().parent
        metrics = self.card("当前显存")
        for prefix, title in (("vram", "预留显存"), ("gtt", "共享内存（GTT）")):
            used = read(gpu / f"mem_info_{prefix}_used")
            total = read(gpu / f"mem_info_{prefix}_total")
            if used.isdecimal() and total.isdecimal():
                metrics.addWidget(label(f"{title}    {int(used) / 2**30:.1f} / "
                                        f"{int(total) / 2**30:.1f} GiB"))

        card = self.card("预留显存分配", "保存后请重启。预留容量越大，留给系统的内存越少。")
        path = gpu / "uma/carveout"
        if not path.exists():
            card.addWidget(label("当前驱动未提供可写接口。可在 BIOS 的 UMA Frame Buffer Size 调整。"))
            return

        options = {}
        for line in (path.parent / "carveout_options").read_text().splitlines():
            index, separator, description = line.partition(":")
            if separator and index.strip().isdecimal():
                description = description.strip()
                options[index.strip()] = (description[1:-1]
                                          if description.startswith("(") and description.endswith(")")
                                          else description)
        current = read(path)
        if current not in options:
            raise RuntimeError("驱动返回了无法识别的显存档位")
        selected = combo(options.items(), current)
        selected.setAccessibleName("预留显存容量")
        configured = label(f"下次启动配置    {options[current]}")
        card.addWidget(configured)

        def save():
            target = selected.currentData()
            if target not in options:
                raise ValueError("请选择驱动支持的显存档位")
            if target != read(path):
                if os.access(path, os.W_OK):
                    write_checked(path, target)
                else:
                    result = subprocess.run(
                        ["/usr/bin/pkexec", "/usr/bin/tee", str(path)],
                        input=f"{target}\n", capture_output=True, text=True, timeout=90,
                    )
                    if result.returncode:
                        raise RuntimeError(result.stderr.strip() or "管理员授权未完成")
                    if read(path) != target:
                        raise RuntimeError("驱动返回的配置与所选档位不同")
            configured.setText(f"下次启动配置    {options[target]}")

        self.field(card, selected, save)

    def keyboard_page(self):
        maximum = keyboard("GetMaxBrightness")
        current = keyboard("GetBrightness")
        if maximum is None or current is None or maximum <= 0:
            raise RuntimeError("当前无法访问键盘背光")
        control = combo([(i, "关闭" if i == 0 else f"{i} 档")
                         for i in range(maximum + 1)], current)
        control.setAccessibleName("键盘背光亮度")

        def apply():
            selected = control.currentData()
            if selected is None or not 0 <= selected <= keyboard("GetMaxBrightness"):
                raise RuntimeError("键盘背光档位已变化，请读取当前值")
            if selected != keyboard("GetBrightness"):
                keyboard("SetBrightness", "i", str(selected))
                if keyboard("GetBrightness") != selected:
                    raise RuntimeError("读取到的背光档位与所选档位不同")

        self.field(self.card("键盘背光亮度"), control, apply)

    def lightbar_page(self):
        saved = flow_lightbar.saved_effect() or flow_lightbar.DEFAULT
        mode, first, second, pace, level = saved
        card = self.card("背窗灯条")
        controls = QGridLayout()
        card.addLayout(controls)

        effect = combo([("static", "常亮"), ("breathe", "双色呼吸"), ("cycle", "色彩循环"),
                        ("rainbow", "彩虹"), ("strobe", "频闪")], mode)
        primary = QLineEdit(first if first.startswith("#") else f"#{first}")
        secondary = QLineEdit(second if second.startswith("#") else f"#{second}")
        speed = combo([("slow", "慢"), ("normal", "正常"), ("fast", "快")], pace)
        brightness = combo([(0, "关闭"), (1, "低"), (2, "中"), (3, "高")], level)
        for row, (title, control) in enumerate((
            ("灯效", effect), ("主色", primary), ("第二颜色", secondary),
            ("动画速度", speed), ("亮度", brightness),
        )):
            title_widget = label(title)
            title_widget.setBuddy(control)
            control.setAccessibleName(title)
            controls.addWidget(title_widget, row, 0)
            controls.addWidget(control, row, 1)

        def update_controls():
            selected = effect.currentData()
            enabled = brightness.currentData() != 0
            effect.setEnabled(enabled)
            primary.setEnabled(enabled and selected in ("static", "breathe", "strobe"))
            secondary.setEnabled(enabled and selected == "breathe")
            speed.setEnabled(enabled and selected != "static")

        def save():
            settings = [effect.currentData(), primary.text().strip(), secondary.text().strip(),
                        speed.currentData(), brightness.currentData()]
            flow_lightbar.apply(settings)
            flow_lightbar.save_effect(settings)

        effect.currentIndexChanged.connect(update_controls)
        brightness.currentIndexChanged.connect(update_controls)
        update_controls()
        apply = QPushButton("应用")
        apply.clicked.connect(lambda: self.act(save))
        card.addWidget(apply, alignment=Qt.AlignmentFlag.AlignRight)

    def peripherals_page(self):
        tabs = QTabWidget()
        self.body.addWidget(tabs)
        original = self.body
        try:
            for title, build in (("耳机", self.cetra_page), ("键盘", self.falchion_page),
                                 ("硬盘盒", self.arion_page)):
                page = QWidget()
                self.body = QVBoxLayout(page)
                self.body.setContentsMargins(8, 12, 8, 8)
                tabs.addTab(page, title)
                try:
                    build()
                except ERRORS as error:
                    self.body.addWidget(label(f"无法读取设备 · {error}"))
                self.body.addStretch()
        finally:
            self.body = original

    def openrgb_controls(self, card, kind):
        devices = flow_peripherals.openrgb_devices()
        matches = [(index, name) for index, name in devices
                   if kind.lower() in name.lower() or
                   (kind == "falchion" and "keyboard" in name.lower())]
        if not matches:
            card.addWidget(label("OpenRGB 已安装，但没有识别到对应设备。请先在 OpenRGB 中确认设备支持。"))
            return
        selector = combo(matches, matches[0][0])
        color = QLineEdit("#00AEEF")
        color.setMaximumWidth(120)
        modes = combo([(("Static"), "静态"), (("Breathing"), "呼吸"),
                       (("Rainbow"), "彩虹")], "Static")
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label("设备"))
        layout.addWidget(selector)
        layout.addWidget(label("模式"))
        layout.addWidget(modes)
        layout.addWidget(label("颜色"))
        layout.addWidget(color)
        apply = QPushButton("应用灯效")
        apply.clicked.connect(lambda: self.act(lambda: flow_peripherals.set_openrgb(
            selector.currentData(), modes.currentData(), color.text().strip())))
        layout.addWidget(apply)
        card.addWidget(row)

    def cetra_page(self):
        self.card("ROG Cetra True Wireless SpeedNova",
                  "USB 接收器已连接" if flow_peripherals.connected(flow_peripherals.CETRA)
                  else "USB 接收器未连接")
        for kind, title in (("sink", "耳机播放"), ("source", "耳机麦克风")):
            def endpoint(kind=kind):
                nodes = json.loads(command("pactl", "-f", "json", "list", f"{kind}s"))
                return flow_peripherals.cetra_endpoint(nodes)

            current = endpoint()
            card = self.card(title)
            if current is None:
                card.addWidget(label("当前没有可用的音频设备。连接接收器后点击「读取当前值」。"))
                continue
            levels = [int(item["value_percent"].rstrip("%"))
                      for item in current["volume"].values()]
            percent = round(sum(levels) / len(levels)) if levels else 0
            controls = QWidget()
            row = QHBoxLayout(controls)
            row.setContentsMargins(0, 0, 0, 0)
            volume = spin(0, max(100, percent), percent, " %")
            volume.setAccessibleName(f"{title}音量")
            mute = QCheckBox("静音")
            mute.setChecked(current["mute"])
            row.addWidget(volume)
            row.addWidget(mute)
            toggle = QPushButton("设为默认")
            row.addWidget(toggle)

            def target(endpoint=endpoint):
                node = endpoint()
                if node is None:
                    raise RuntimeError("耳机音频设备已断开")
                return node

            def apply(kind=kind, volume=volume, mute=mute, target=target):
                node = target()
                name = node["name"]
                current_levels = [int(item["value_percent"].rstrip("%"))
                                  for item in node["volume"].values()]
                average = round(sum(current_levels) / len(current_levels)) if current_levels else 0
                if average != volume.value():
                    command("pactl", f"set-{kind}-volume", name, f"{volume.value()}%")
                if node["mute"] != mute.isChecked():
                    command("pactl", f"set-{kind}-mute", name, str(int(mute.isChecked())))

            toggle.clicked.connect(lambda _=False, kind=kind, target=target: self.act(
                lambda: command("pactl", f"set-default-{kind}", target()["name"])
            ))
            self.field(card, controls, apply)

        settings = flow_peripherals.saved_peripherals(with_defaults=False)
        anc = self.card("主动降噪")
        anc.addWidget(label(
            "使用 G-Helper 已验证的 Cetra SpeedNova HID 协议，设置会写入耳机并在登录时恢复。"
        ))
        anc_row = QWidget()
        anc_layout = QHBoxLayout(anc_row)
        anc_layout.setContentsMargins(0, 0, 0, 0)
        anc_mode = combo([(0, "关闭"), (1, "主动降噪"), (2, "环境声")], settings.get("anc_mode", 0))
        adaptive = QCheckBox("自适应 ANC")
        adaptive.setChecked(settings.get("anc_adaptive", False))
        level = spin(0, 100, settings.get("anc_level", 0), " %")
        anc_layout.addWidget(anc_mode)
        anc_layout.addWidget(adaptive)
        anc_layout.addWidget(label("强度"))
        anc_layout.addWidget(level)
        anc.addWidget(anc_row)

        def apply_anc():
            flow_peripherals.cetra_set_anc(anc_mode.currentData(), adaptive.isChecked(), level.value())
            settings.update(anc_mode=anc_mode.currentData(), anc_adaptive=adaptive.isChecked(), anc_level=level.value())
            flow_peripherals.save_peripherals(settings)

        anc_apply = QPushButton("应用 ANC")
        anc_apply.clicked.connect(lambda: self.act(apply_anc))
        anc.addWidget(anc_apply, alignment=Qt.AlignmentFlag.AlignRight)

        eq = self.card("耳机 EQ",
                       "十段 EQ 直接写入 Cetra 固件，不依赖 EasyEffects。数值范围 0–100，中间值约为平直。")
        eq_enabled = QCheckBox("启用 EQ")
        eq_enabled.setChecked(settings.get("eq_enabled", False))
        eq.addWidget(eq_enabled, alignment=Qt.AlignmentFlag.AlignLeft)
        eq_grid = QGridLayout()
        gains = []
        for index, value in enumerate(settings.get("eq_gains", [50] * 10)):
            control = spin(0, 100, value)
            control.setAccessibleName(f"EQ 第 {index + 1} 段")
            gains.append(control)
            eq_grid.addWidget(label(f"{index + 1}"), index // 5, (index % 5) * 2)
            eq_grid.addWidget(control, index // 5, (index % 5) * 2 + 1)
        eq.addLayout(eq_grid)

        def apply_eq():
            values = [control.value() for control in gains]
            flow_peripherals.cetra_set_eq(eq_enabled.isChecked(), values)
            settings.update(eq_enabled=eq_enabled.isChecked(), eq_gains=values)
            flow_peripherals.save_peripherals(settings)

        eq_apply = QPushButton("应用 EQ")
        eq_apply.clicked.connect(lambda: self.act(apply_eq))
        eq.addWidget(eq_apply, alignment=Qt.AlignmentFlag.AlignRight)


    def falchion_page(self):
        connected = flow_peripherals.connected(flow_peripherals.FALCHION)
        self.card("ROG Falchion Ace HFX", "USB 已连接" if connected else "USB 未连接")
        card = self.card("键盘板载设置",
                         "机身多功能键和触摸条可调整 RGB 亮度与触发行程。"
                         "背面的 RT／N 开关可切换 Rapid Trigger。")
        guide = QPushButton("打开华硕键盘说明")
        guide.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(
            "https://rog.asus.com/keyboards/keyboards/compact/rog-falchion-ace-hfx/"
        )))
        card.addWidget(guide, alignment=Qt.AlignmentFlag.AlignLeft)
        rgb = self.card("键盘灯效",
                        "使用 G-Helper 的 Falchion HID 灯效报文，配置会写入键盘并在登录时恢复。")
        settings = flow_peripherals.saved_peripherals(with_defaults=False)
        rgb_row = QWidget()
        rgb_layout = QHBoxLayout(rgb_row)
        rgb_layout.setContentsMargins(0, 0, 0, 0)
        rgb_mode = combo([("static", "静态"), ("breathe", "呼吸"), ("rainbow", "彩虹"), ("strobe", "频闪")], settings.get("keyboard_mode", "static"))
        rgb_color = QLineEdit("#%02X%02X%02X" % tuple(settings.get("keyboard_color", [0, 174, 239])))
        rgb_color.setMaximumWidth(100)
        rgb_speed = combo([(255, "慢"), (30, "正常"), (10, "快")], settings.get("keyboard_speed", 30))
        rgb_brightness = spin(0, 100, settings.get("keyboard_brightness", 100), " %")
        rgb_layout.addWidget(rgb_mode)
        rgb_layout.addWidget(rgb_color)
        rgb_layout.addWidget(rgb_speed)
        rgb_layout.addWidget(rgb_brightness)
        rgb.addWidget(rgb_row)

        def apply_rgb():
            value = rgb_color.text().strip().removeprefix("#")
            if len(value) != 6:
                raise ValueError("颜色请输入六位十六进制值，例如 #00AEEF")
            color = list(bytes.fromhex(value))
            flow_peripherals.falchion_set_lighting(rgb_mode.currentData(), color, rgb_speed.currentData(), rgb_brightness.value())
            settings.update(keyboard_mode=rgb_mode.currentData(), keyboard_color=color, keyboard_speed=rgb_speed.currentData(), keyboard_brightness=rgb_brightness.value())
            flow_peripherals.save_peripherals(settings)

        rgb_apply = QPushButton("应用灯效")
        rgb_apply.clicked.connect(lambda: self.act(apply_rgb))
        rgb.addWidget(rgb_apply, alignment=Qt.AlignmentFlag.AlignRight)
        tuning = self.card("触发行程与 Rapid Trigger")
        tuning.addWidget(label(
            "这两个参数由 Falchion Ace HFX 的板载配置保存。Linux 当前没有公开的写入协议，"
            "因此面板不会伪造 HID 数据。使用键盘背面的 RT／N 开关和机身多功能键调整后，设置会在键盘断开重连后保留。"
        ))
        card = self.card("系统键盘设置", "键盘布局和按键重复适用于系统中的所有键盘。")
        launch = flow_platform.keyboard_settings_command()
        if launch:
            button = QPushButton("打开系统键盘设置")
            button.clicked.connect(lambda: self.act(lambda: subprocess.Popen(launch, start_new_session=True)))
            card.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        else:
            card.addWidget(label("请从桌面环境的系统设置打开键盘设置。"))

    def arion_page(self):
        data = json.loads(command("lsblk", "--json", "--bytes", "--tree", "--output",
                                  "PATH,TYPE,MODEL,SIZE,FSTYPE,LABEL,MOUNTPOINTS"))
        found = False
        for disk in data["blockdevices"]:
            if disk["type"] != "disk":
                continue
            bridge = flow_peripherals.arion_bridge(disk["path"])
            if bridge is None:
                continue
            found = True
            speed = read(bridge / "speed")
            capacity = disk["size"] / 2**30
            self.card("ROG Strix Arion",
                      f"{disk['model']}    {capacity:.1f} GiB    USB {speed} Mb/s")
            settings = flow_peripherals.saved_peripherals(with_defaults=False)
            rgb = self.card("硬盘盒 RGB", "使用 G-Helper 的 Arion SCSI 私有寄存器协议。")
            rgb_row = QWidget()
            rgb_layout = QHBoxLayout(rgb_row)
            rgb_layout.setContentsMargins(0, 0, 0, 0)
            rgb_mode = combo([("static", "静态"), ("cycle", "循环"), ("rainbow", "彩虹"), ("off", "关闭")], settings.get("arion_mode", "static"))
            rgb_color = QLineEdit("#%02X%02X%02X" % tuple(settings.get("arion_color", [0, 174, 239])))
            rgb_color.setMaximumWidth(100)
            rgb_speed = combo([("slow", "慢"), ("normal", "正常"), ("fast", "快")], settings.get("arion_speed", "normal"))
            rgb_brightness = spin(0, 100, settings.get("arion_brightness", 100), " %")
            for widget in (rgb_mode, rgb_color, rgb_speed, rgb_brightness):
                rgb_layout.addWidget(widget)
            rgb.addWidget(rgb_row)

            def apply_arion(disk_path=disk["path"]):
                value = rgb_color.text().strip().removeprefix("#")
                if len(value) != 6:
                    raise ValueError("颜色请输入六位十六进制值，例如 #00AEEF")
                color = list(bytes.fromhex(value))
                flow_peripherals.arion_set_lighting(disk_path, rgb_mode.currentData(), color, rgb_speed.currentData(), rgb_brightness.value())
                settings.update(arion_mode=rgb_mode.currentData(), arion_color=color, arion_speed=rgb_speed.currentData(), arion_brightness=rgb_brightness.value())
                flow_peripherals.save_peripherals(settings)

            apply = QPushButton("应用灯效")
            apply.clicked.connect(lambda: self.act(apply_arion))
            rgb.addWidget(apply, alignment=Qt.AlignmentFlag.AlignRight)
            for part in [disk, *disk.get("children", [])]:
                if not part["fstype"]:
                    continue
                path = part["path"]
                mountpoint = next((p for p in part.get("mountpoints") or [] if p), None)
                card = self.card(part["label"] or path, mountpoint or "卷尚未挂载")
                if mountpoint:
                    button = QPushButton("打开磁盘")
                    button.clicked.connect(lambda _=False, directory=mountpoint: self.act(
                        lambda: self.open_volume(directory)
                    ))
                else:
                    button = QPushButton("挂载")
                    button.clicked.connect(lambda _=False, path=path, disk_path=disk["path"]: self.act(
                        lambda: self.mount_arion(path, disk_path)
                    ))
                card.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        if not found:
            self.card("ROG Strix Arion", "未检测到 USB 磁盘。连接硬盘盒后点击「读取当前值」。")

    def open_volume(self, directory):
        if not Path(directory).is_mount():
            raise RuntimeError("卷已卸载，请读取当前值")
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(directory)):
            raise RuntimeError("无法打开磁盘目录")

    def mount_arion(self, path, disk):
        if flow_peripherals.arion_bridge(disk) is None:
            raise RuntimeError("硬盘盒已断开")
        if path != disk and Path("/sys/class/block", Path(path).name).resolve().parent.name != Path(disk).name:
            raise RuntimeError("磁盘分区已变化，请读取当前值")
        command("udisksctl", "mount", "--block-device", path)
        self.show_page(self.navigation.currentRow())
        self.scroll.widget().findChild(QTabWidget).setCurrentIndex(2)

    def firmware_toggle(self, attribute, title):
        path = ARMOURY / attribute / "current_value"
        card = self.card(title)
        current = read(path)
        if current not in ("0", "1"):
            card.addWidget(label("当前不可用"))
            return
        control = combo([("0", "关闭"), ("1", "开启")], current)
        control.setAccessibleName(title)

        def apply():
            if read(path) != control.currentData():
                write_checked(path, control.currentData())

        self.field(card, control, apply)

    def boot_page(self):
        self.firmware_toggle("boot_sound", "开机音效")

    def ppt_page(self):
        context = power_context()
        quiet = context[0] == "quiet" and flow_platform.is_gz302ea()
        for key, title in PPT_LABELS.items():
            path, minimum, maximum, step, default = ppt_settings(key, quiet)
            if not path.exists():
                raise RuntimeError(f"找不到 {title} 接口")
            current = int(read(path))
            if not minimum <= current <= maximum:
                raise RuntimeError("功耗策略正在切换，请稍后读取当前值")
            control = spin(minimum, maximum, current, " W", step)
            control.setAccessibleName(title)
            card = self.card(title, f"{minimum}–{maximum} W  ·  默认 {default} W")

            def apply(control=control, path=path, minimum=minimum, step=step):
                watts = control.value()
                if (watts - minimum) % step:
                    raise ValueError(f"请按 {step} W 的步长设置")
                if power_context() != context:
                    raise RuntimeError("供电状态或性能模式已变化，请读取当前值")
                write_checked(path, watts)

            def fill_default(_checked=False, ctl=control, value=default):
                ctl.setValue(value)

            self.field(card, control, apply, auxiliary=("填入默认值", fill_default))

    def fan_page(self):
        picker = self.card("风扇")
        selector = combo([(1, "CPU 风扇"), (2, "GPU 风扇")], 1)
        selector.setAccessibleName("选择风扇")
        picker.addWidget(selector, alignment=Qt.AlignmentFlag.AlignLeft)
        box = QWidget()
        container = QVBoxLayout(box)
        container.setContentsMargins(0, 0, 0, 0)
        self.body.addWidget(box)

        def load():
            previous = container.takeAt(0)
            if previous:
                previous.widget().deleteLater()
            self.feedback.clear()
            try:
                container.addWidget(self.fan_editor(selector.currentData(), load))
            except ERRORS as error:
                container.addWidget(label(f"无法读取风扇曲线 · {error}"))

        selector.currentIndexChanged.connect(load)
        load()

    def fan_editor(self, channel, reload_curve):
        enable, nodes, active, original = fan_snapshot(channel)
        context = power_context()
        editor = QFrame()
        editor.setProperty("card", True)
        layout = QVBoxLayout(editor)
        layout.setContentsMargins(16, 14, 16, 14)
        mode = "自定义曲线" if active == "1" else "固件自动"
        layout.addWidget(label(f"八点曲线 · {mode}", "sectionTitle"))
        grid = QGridLayout()
        grid.setSpacing(8)
        for offset in (0, 4):
            for column, header in enumerate(("点位", "温度", "PWM")):
                grid.addWidget(label(header), 0, offset + column)
        grid.setColumnMinimumWidth(3, 14)

        controls = []
        for point in range(8):
            row, offset = point % 4 + 1, point // 4 * 4
            temperature = spin(0, 255, original[point * 2], " °C")
            speed = spin(0, 255, original[point * 2 + 1])
            temperature.setAccessibleName(f"第 {point + 1} 点温度")
            speed.setAccessibleName(f"第 {point + 1} 点 PWM")
            grid.addWidget(label(str(point + 1)), row, offset)
            grid.addWidget(temperature, row, offset + 1)
            grid.addWidget(speed, row, offset + 2)
            controls.extend((temperature, speed))
        layout.addLayout(grid)

        def change(action):
            if power_context() != context or fan_snapshot(channel) != (enable, nodes, active, original):
                reload_curve()
                raise RuntimeError("电源模式或风扇设置已变化，已读取当前值")
            if action == "apply":
                points = [control.value() for control in controls]
                validate_curve(points)
                if points != original or active != "1":
                    apply_fan_curve(enable, nodes, original, points)
            elif action == "auto":
                write_checked(enable, 2)
            else:
                write_checked(enable, 3, expected=2)
            reload_curve()

        actions = QHBoxLayout()
        for text, action in (("切回自动", "auto"), ("恢复出厂曲线", "reset")):
            button = QPushButton(text)
            if action == "reset":
                def confirm(_checked=False, button=button):
                    if button.text() == "确认恢复出厂曲线":
                        button.setText("恢复出厂曲线")
                        self.act(lambda: change("reset"))
                    else:
                        button.setText("确认恢复出厂曲线")
                        QTimer.singleShot(4000, button, lambda: button.setText("恢复出厂曲线"))
                button.clicked.connect(confirm)
            else:
                button.clicked.connect(lambda: self.act(lambda: change("auto")))
            actions.addWidget(button)
        actions.addStretch()
        apply = QPushButton("应用曲线")
        apply.clicked.connect(lambda: self.act(lambda: change("apply")))
        actions.addWidget(apply)
        layout.addLayout(actions)
        return editor


def main():
    parser = argparse.ArgumentParser(description=TITLE)
    parser.add_argument("--status", action="store_true", help="在终端查看硬件状态")
    parser.add_argument("--watch-modes", action="store_true", help="监听插电状态和固件模式变化")
    parser.add_argument("--restore-lightbar", action="store_true", help="恢复已保存的背窗灯效")
    parser.add_argument("--restore-peripherals", action="store_true", help="恢复耳机和键盘外设设置")
    parser.add_argument("--no-peripherals", action="store_true", help="隐藏外设设置栏")
    args = parser.parse_args()
    if args.status:
        print(status())
        return
    if args.watch_modes:
        watch_modes()
        return
    if args.restore_lightbar:
        saved = flow_lightbar.saved_effect()
        if saved:
            flow_lightbar.apply(saved)
        return
    if args.restore_peripherals:
        flow_peripherals.restore_peripherals()
        return

    app = QApplication([sys.argv[0]])
    app.setApplicationName(TITLE)
    app.setDesktopFileName("io.local.FlowZ13Control")
    runtime = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.RuntimeLocation)
    socket_name = "flow-z13-core.sock" if args.no_peripherals else "flow-z13-control.sock"
    endpoint = str(Path(runtime) / socket_name)
    lock = QLockFile(endpoint + ".lock")
    if not lock.tryLock(0):
        existing = QLocalSocket()
        existing.connectToServer(endpoint)
        existing.waitForConnected(400)
        return
    QLocalServer.removeServer(endpoint)
    server = QLocalServer()
    window = Panel(show_peripherals=not args.no_peripherals)

    def present():
        while server.hasPendingConnections():
            server.nextPendingConnection().deleteLater()
        window.showNormal()
        window.raise_()
        window.activateWindow()

    server.newConnection.connect(present)
    if not server.listen(endpoint):
        raise RuntimeError(server.errorString())
    window.show()
    try:
        sys.exit(app.exec())
    finally:
        server.close()
        lock.unlock()


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError) as error:
        sys.exit(str(error))
