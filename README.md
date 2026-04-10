# GEE Desktop (macOS)

基于 Python + PySide6 + Google Earth Engine 的桌面数据获取工具。

本项目面向常见遥感下载场景，提供：
- 行政区边界查询与导出（GeoJSON / SHP）
- DEM 下载（NASADEM / SRTM / ALOS）
- 多专题遥感数据获取（光学、雷达、土地覆盖、气象、夜光）
- 导出策略分流（直链下载 / Drive 导出）
- 任务进度、日志和 ETA 展示

## 项目描述

应用采用三层结构：
- UI 层：`app/ui/main_window.py` 负责表单交互、任务触发、状态展示
- 服务层：`app/services/ee_client.py` 与 `app/services/download_manager.py` 负责请求构建与导出执行
- 模型层：`app/models.py` 定义请求、导出计划与任务状态数据结构

目标是让非编程用户也能通过桌面界面完成遥感数据请求、导出与结果落地。

## 快速开始

### 1) 环境准备
- Python 3.11+
- 已完成 Earth Engine 账号授权（本项目默认不自动弹交互认证）

### 2) 安装依赖

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3) 启动应用

```bash
python -m app.main
```

## 认证说明

- Earth Engine：应用启动时执行 `ee.Initialize()`。
- Drive OAuth：仅当导出策略为 Drive 时触发。
- 本地缓存目录：`~/Library/Application Support/EE Desktop/`

## 目录结构

```text
app/
	main.py
	config.py
	models.py
	services/
		ee_client.py
		download_manager.py
		drive_client.py
	ui/
		main_window.py
		workers.py
	review/
		data_request_core_logic.py
scripts/
	package_macos.sh
	random_remote_tasks_smoke.py
tests/
	test_download_manager.py
	test_ee_client_logic.py
downloads/      # 运行产物目录（仅保留 .gitkeep）
logs/           # 运行日志目录（仅保留 .gitkeep）
checkpoints/    # 占位目录（仅保留 .gitkeep）
data/           # 占位目录（仅保留 .gitkeep）
models/         # 占位目录（仅保留 .gitkeep）
notebooks/      # 占位目录（仅保留 .gitkeep）
```

## 质量验证

```bash
python -m pytest -q
```

随机任务烟测：

```bash
PYTHONPATH=. python scripts/random_remote_tasks_smoke.py --count 10 --seed 20260413
```

## 打包（macOS）

```bash
chmod +x scripts/package_macos.sh
./scripts/package_macos.sh
```

产物默认输出到 `dist/`。
