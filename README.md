# Flow Z13 Linux 控制面板

面向 ROG Flow Z13 和部分 ROG USB 外设。实机基线为 ROG Flow Z13 GZ302EA + Fedora 45 KDE。硬件选项由内核、固件、设备和权限共同决定。

## 运行与诊断

需要 Python 3.10+ 和 PySide6。使用发行版提供的 PySide6，或者在虚拟环境中安装。请用同一个 Python 启动面板和安装用户集成。

    python3 -m venv .venv
    .venv/bin/python -m pip install PySide6
    .venv/bin/python install.py --diagnose
    .venv/bin/python flow-control.py --status
    .venv/bin/python flow-control.py --no-peripherals

系统 Python 已有 PySide6 时，可继续运行 ./flow-control.py。应用启动器引用当前源码目录和 Python 路径，移动目录后需要重新生成。

| 功能 | 接口与范围 |
| --- | --- |
| 性能模式 | 通过 busctl 探测 Power Profiles 的新旧 D-Bus 服务。需要 power-profiles-daemon 或 tuned-ppd 提供接口 |
| 电池、PPT、风扇与固件选项 | 需要相应的 sysfs 节点。自动散热预设和 sysfs 权限服务限定 GZ302EA |
| 内屏亮度、刷新率 | 面板内使用 KDE 的 kscreen-doctor。其他桌面使用系统显示设置。固件 Overdrive 独立检测 |
| 键盘设置 | 提供 KDE 和 GNOME 的系统设置入口，其他桌面可从系统设置打开 |
| Cetra SpeedNova、Falchion Ace HFX | 支持 ANC/EQ 和 RGB 的实现，依赖对应 USB HID 控制接口。Falchion 触发行程和快速触发仍需板载调整 |
| ROG Strix Arion | 用户已在 Fedora 确认 RGB 可用。需要 sg 内核驱动和对应 SCSI 节点的权限 |
| AMD 显存分配 | 只使用驱动提供的 UMA 接口。缺少可写接口时需通过 BIOS 调整 |

Ubuntu、Debian、Arch 和 openSUSE 等发行版属于待验证目标。未完成跨发行版硬件测试，也未制作发行包。非 systemd 环境可手动启动面板，具体功能仍依赖系统服务和工具。支持 XDG 自启动的桌面可使用 --xdg-autostart 恢复外设。非 systemd 环境的设备节点和 sysfs 写权限仍需单独配置。

## 安装集成文件

安装器默认预览，--stage 将生成文件写入暂存目录。用户集成遵循 XDG 路径。已有不同版本的文件默认保留。执行 --apply 只写文件，不启用服务。

    python3 install.py --stage /tmp/flow-z13-user
    python3 install.py --root --stage /tmp/flow-z13-system

新安装可用下列命令。虚拟环境用户应以同一环境的 Python 执行第一条命令。重载规则后重新插拔外设，内置背窗可重启后验证。

    python3 install.py --apply
    sudo python3 install.py --root --apply
    sudo udevadm control --reload-rules
    systemctl --user daemon-reload

未使用图形会话 systemd 用户服务的桌面可用 python3 install.py --with-peripherals --xdg-autostart --apply。只选择一种登录恢复方式，避免重复写设备。

外设规则需要支持 uaccess 的 udev 与本地桌面会话。Arion 规则同时匹配 USB 和 SCSI 标识。原始 SCSI 节点也能传递灯效之外的命令，仅在信任本地用户的机器上安装该规则。外设恢复只重放已保存的设置，跳过未连接的设备。登录后才接入的设备可手动应用。背窗手动恢复命令为 ./flow-control.py --restore-lightbar。已配置的 KDE 侧键仍可使用原入口。

只有 GZ302EA 可用 --thermal 生成散热及系统权限服务。系统安装可用 --user 指定普通桌面用户。安装后可分别启用系统服务 flow-z13-permissions.service 和用户服务 flow-z13-modes.service。已有配置建议先暂存、比较与备份。

## 散热策略

登录 KDE 后，用户服务 `flow-z13-modes.service` 在供电变化、唤醒和切换固件模式时加载下面的预设。面板的「性能模式」页可重新应用当前档位。手动修改曲线或 PPT 会保持到下一次加载预设。省电模式使用 asus-nb-wmi 接口设置 15 W，插电和电池下均启用。平衡与性能只在插电时加载自定义策略。概览显示实时封装 PPT。

| 模式 | PL1 / PL2 / PL3 目标 (W) | 双风扇策略 | CPU 峰值 | 末 5 秒平均 PPT |
| --- | --- | --- | --- | --- |
| 省电 | 15 / 15 / 18 | 固件自动 | 59.3 °C | 15 W |
| 平衡 | 42 / 46 / 52 | 75 °C 时 37% / 39% | 80.8 °C | 46 W |
| 性能 | 52 / 55 / 60 | 75 °C 时 45% / 47% | 82.3 °C | 55 W |

数据来自本机插电时每档 40 秒的 16 进程 zlib 压缩测试，每 0.5 秒采样一次。CPU 温度取 k10temp，PPT 取 amdgpu 的 power1_average。测试期间有其他桌面应用运行。短测尚不能判断长期稳态功耗、游戏负载温度或相变片的相对效果。

在终端运行 `systemctl --user disable --now flow-z13-modes.service` 可停止自动加载。停止后切换一次 KDE 电源模式，让固件重新选择策略。运行 `systemctl --user enable --now flow-z13-modes.service` 可重新开启自动加载。

## 开发与发布

运行 python3 -m unittest discover -s tests -v。报告兼容性时请附上机型、发行版、桌面、内核版本以及对应功能的验证结果。

项目采用 [GPL-3.0](LICENSE)。上游来源见 [第三方署名](THIRD_PARTY.md)。

## 公开版默认配置

安装器默认配置启动器使用 `--no-peripherals`，侧栏隐藏 Cetra、Falchion 和 Arion 的外设页，内置键盘背光与背窗灯条保留。预览方式如下。

    ./flow-control.py --no-peripherals
    python3 install.py --no-peripherals
    python3 install.py --root --no-peripherals

从全新环境按上述参数安装时，不生成外设恢复服务，也不生成这三个 USB 外设的授权规则。该选项不会清理此前安装的规则、服务或配置。现有 Fedora 安装可继续无参数启动，保留外设页。如需外设功能，安装用户文件和系统规则时均添加 --with-peripherals。

## 跨发行版验证记录

| 目标 | 已完成 | 待验证 |
| --- | --- | --- |
| Ubuntu 24.04 GNOME | Fedora 离屏模拟 GNOME，确认显示页使用桌面设置提示、跳过 KScreen 且保留固件 Overdrive | 实际 GNOME 会话、安装与登录恢复、真机写入 |
| Arch KDE Plasma | Fedora 离屏模拟 KDE 和 KScreen 返回值，确认亮度、同分辨率刷新率和 KDE 键盘入口 | 实际 Plasma 会话、安装与登录恢复、真机写入 |

两套基础镜像的下载均因连接提前中断而失败，因此本轮没有在对应发行版内运行测试。在真实会话验证时，先记录 python3 install.py --diagnose 与 ./flow-control.py --status，再检查 GUI 和暂存安装。任何充电、功耗和风扇写入验证都需在支持的实体机上单独执行。
