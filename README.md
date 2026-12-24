# S16 Smart Trainer

[![Windows 11 x64](https://img.shields.io/badge/Platform-Windows%2011%20x64-0078D6?logo=windows11&logoColor=white)](#快速开始)
[![Python 3.12](https://img.shields.io/badge/Python-3.11--3.14-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![PySide6](https://img.shields.io/badge/UI-PySide6%20Cockpit-00E599)](#核心特性)
[![Tests](https://img.shields.io/badge/Tests-50%20passed-00C985)](#开发与构建)

**面向麦瑞克 MERACH S16 动感单车的 Windows 离线智能骑行训练器**（开源原生桌面客户端）。  
通过标准 BLE FTMS + 心率广播协议直连单车与心率设备，提供深色骑行驾驶舱 UI、ZWO 结构化课表自动控阻、独立功率标定与心率负荷分析，并自动导出经 Garmin FIT SDK 独立复读校验的 `FIT / CSV / JSON` 训练记录。

> **Local-first offline Windows indoor cycling trainer for the MERACH S16 spin bike.**  
> Supports native BLE FTMS resistance control, standard BLE Heart Rate Service (`0x180D`), `.zwo` structured workouts, dark/light cockpit HUD, power calibration, Banister HR-TRIMP & aerobic decoupling analytics, and crash-safe `FIT / CSV / JSON` export.

![S16 Smart Trainer Dark Cockpit](docs/images/cockpit-dark.png)

---

## 核心特性

- **双主题骑行驾驶舱 UI（深色驾驶舱 / 浅色模式一键切换）**：
  - 专为暗光/晚间室内骑行设计的暗黑曜石 + 荧光薄荷绿高对比大字号 HUD，支持 `F11` 全屏及训练期自动防息屏；
  - 实时 **踏频目标区间条（护膝预警变色）**、**心率 Z1–Z5 区间与实时 TRIMP**、**本段/总课程双进度条**；
  - **动态纵轴起步的强度着色剖面图与近 3 分钟实时曲线**：自动避开 `0 W / 0 档` 空白区间，将常用档位与功率阶梯清晰放大，实时曲线叠加功率、参考目标、心率与踏频。
- **严谨的 BLE FTMS 控阻与安全护栏**：
  - 支持「手动设档」「课程阻力（支持整体偏移与踩踏自动启动）」「功率映射（基于本车实测标定表）」三种控制模式；
  - 内置串行阻力事务、自动限速（单次 ≤2 档、指令间隔 ≥2 s）、低踏频（`<45 rpm`）或断连暂停升档、异常掉线自动移交车端旋钮与一键恢复自动控阻。
- **ZWO 结构化课程库与 S16 档位扩展**：
  - 兼容 Zwift `.zwo`（`Warmup / Cooldown / SteadyState / Ramp / IntervalsT / FreeRide`），并扩展 `Resistance`、`CadenceLow`、`CadenceHigh` 与分段语音提示；
  - 内置本地课程搜索、收藏、双击单段改档及语音口令播报。
- **真实数据口径与训后可视化报告**：
  - 严格区分 **单车 FTMS 上报功率**、**心率参照估算功率** 与 **外部独立功率计实测**，无独立功率计时 `IF / TSS` 保持留空绝不造假；
  - 内置 **Banister 心率负荷（HR-TRIMP）**、**前后半程有氧解耦率（Aerobic Decoupling）**、**心率估算消耗（kcal）** 及 **Z1–Z5 心率区间可视化分布图**。
- **崩溃可恢复记录与标准 FIT 导出**：
  - 训练全程实时落盘 `pending.jsonl` 事务日志，意外断电/闪退后可无损恢复；
  - 自动导出同名 `.fit` / `.csv` / `.json`，可直接上传至 Intervals.icu、Garmin Connect、Strava 等平台（内附 Garmin FIT SDK 独立校验工具）。
- **内置无硬件模拟模式（`--mock`）**：
  - 无需真实单车与心率带即可完整体验 GATT 协议流、自动控阻、标定向导与 FIT 导出。

---

## 快速开始

### 方式一：下载 Windows 便携版（推荐普通用户）
1. 前往 [Releases](../../releases) 下载最新的 **`S16SmartTrainer-win-x64.zip`**；
2. 完整解压到任意目录（保留同目录的 `_internal` 文件夹）；
3. 双击 **`S16SmartTrainer.exe`** 运行：
   - **无硬件体验**：打开「设备与设置」→ 点击 **启用模拟设备**；
   - **实机骑行**：唤醒 S16 并开启手表/心率带标准 BLE 心率广播 → 点击 **扫描 BLE** → 分别连接单车与心率设备 → 在「课程」页导入或选择 `.zwo` 课表，点击 **踩踏启动**。

### 方式二：从源码运行与开发

环境要求：**Windows 11 x64**、**Python 3.11–3.14**（推荐 3.12）与 [`uv`](https://docs.astral.sh/uv/)。

```powershell
# 同步锁定依赖
uv sync --locked --python 3.12

# 启动实机版 / 启动无硬件模拟驾驶舱
uv run trainer_app.py
uv run trainer_app.py --mock

# 运行全量单元测试（50 项）
uv run pytest -q

# 打包 Windows x64 便携版（输出至 dist/<版本号>/）
uv run python -m tools.build_windows
```

### 离线仿真与 FIT 独立校验工具

```powershell
uv run python -m tools.simulate_ride build\mock-activity
$ride = Get-ChildItem -LiteralPath 'build\mock-activity' -Filter '*.fit' | Sort-Object LastWriteTime -Descending | Select-Object -First 1
uv run python -m tools.verify_fit $ride.FullName --report build\garmin-validation.json
uv run python -m tools.simulate_mapping build\mock-mapping.json
```

---

## 源码架构

| 模块 | 职责说明 |
| --- | --- |
| `s16trainer/protocol.py`、`ftms.py`、`bluetooth.py` | BLE GATT 设备发现、FTMS/HRS 解码、串行阻力控制事务与自动重连 |
| `s16trainer/mock.py` | 复用同一 GATT 管理路径的模拟单车与心率设备 |
| `s16trainer/workouts.py`、`trainer.py`、`control.py` | ZWO 解析、单调时钟调度、档位/功率查表控制与限速保护 |
| `s16trainer/calibration.py`、`calibration_dialog.py`、`heart_map.py`、`ride_grid.py` | 稳态踏频功率标定、外部功率计对照与心率参照网格估算 |
| `s16trainer/recording.py`、`analytics.py` | 可恢复训练日志、FIT/CSV/JSON 导出、HR-TRIMP 与有氧解耦统计 |
| `s16trainer/window.py`、`charts.py`、`entry.py` | PySide6 深浅双主题驾驶舱界面、动态纵轴图表与程序入口 |
| `tools/` | Windows PyInstaller 打包、仿真骑行、FIT 校验与首骑映射辅助脚本 |

---

## 文档导航

- [操作手册](docs/操作手册.md) — 连接、踩踏启动、功率标定与恢复导出说明
- [实机验收指南](docs/实机验收.md) — Windows 真实蓝牙换档、双连接与外置功率计核对清单
- [仿真与校验结果](docs/验证结果.md) — 自动化测试、Garmin FIT SDK 复读与崩溃恢复记录
- [第三方组件与协议说明](docs/第三方组件.md) — PySide6 (LGPL/GPL)、Bleak、FIT SDK 等依赖与合规许可

---

## 隐私与开源合规说明

- 本软件为 **100% 本地离线运行**，不向任何第三方服务器上传蓝牙地址、心率或训练记录；
- 所有运行配置（`settings.ini`）、个人标定表、设备绑定与训练记录均保存在本机 `%LOCALAPPDATA%\S16 Smart Trainer` 与用户自选导出目录中，不随源码仓库分发；
- 本项目使用 PySide6（LGPL-3.0-only / GPL-3.0-only），对应许可全文见 `docs/licenses/`。
