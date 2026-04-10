from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from datetime import datetime
import threading
import time
from typing import Any, Callable

from PySide6.QtCore import QDate, QThreadPool, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QScrollArea,
    QSplitter,
    QSpinBox,
    QStackedWidget,
    QStatusBar,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.models import AppConfig, BoundaryQuery, DataType, DemQuery, ImageryQuery, RasterExportRequest, TaskStatus
from app.services.download_manager import DownloadManager
from app.services.ee_client import EEClient
from app.ui.workers import Worker


REGION_PRESETS: dict[str, dict[str, Any]] = {
    "中国（全国）": {
        "type": "Polygon",
        "coordinates": [[[73.0, 18.0], [135.0, 18.0], [135.0, 54.0], [73.0, 54.0], [73.0, 18.0]]],
    },
    "北京市": {
        "type": "Polygon",
        "coordinates": [[[115.7, 39.4], [117.4, 39.4], [117.4, 41.1], [115.7, 41.1], [115.7, 39.4]]],
    },
    "长三角": {
        "type": "Polygon",
        "coordinates": [[[118.0, 29.0], [123.0, 29.0], [123.0, 33.5], [118.0, 33.5], [118.0, 29.0]]],
    },
    "粤港澳": {
        "type": "Polygon",
        "coordinates": [[[111.8, 21.5], [115.5, 21.5], [115.5, 24.8], [111.8, 24.8], [111.8, 21.5]]],
    },
}

DATASET_CATALOG: dict[str, dict[str, Any]] = {
    "Landsat 8/9 地表反射率（30m）": {
        "key": "landsat_c2_l2",
        "category": "optical",
        "scale": 30,
        "bands_count": 4,
        "cloud": True,
        "desc": "长时序多光谱数据，适合土地利用变化、长期生态分析。",
    },
    "Sentinel-2 SR（10m）": {
        "key": "sentinel2_sr",
        "category": "optical",
        "scale": 10,
        "bands_count": 4,
        "cloud": True,
        "desc": "10 米分辨率，约 5 天重访，适合精细地物识别与植被监测。",
    },
    "MODIS 地表反射率（500m）": {
        "key": "modis_reflectance",
        "category": "optical",
        "scale": 500,
        "bands_count": 3,
        "cloud": False,
        "desc": "日尺度全球覆盖，适合大范围环境监测与长时间序列分析。",
    },
    "Sentinel-1 雷达（10m）": {
        "key": "sentinel1_grd",
        "category": "radar",
        "scale": 10,
        "bands_count": 2,
        "cloud": False,
        "desc": "全天时全天候 SAR，可穿云，适合洪水、水体与地表形变监测。",
    },
    "ESA WorldCover（10m）": {
        "key": "esa_worldcover",
        "category": "landcover",
        "scale": 10,
        "bands_count": 1,
        "cloud": False,
        "desc": "全球 10 米静态土地覆盖图，适合底图与分类参考。",
    },
    "Dynamic World（10m）": {
        "key": "dynamic_world",
        "category": "landcover",
        "scale": 10,
        "bands_count": 1,
        "cloud": False,
        "desc": "基于深度学习的近实时动态地表覆盖分类。",
    },
    "CHIRPS 降水累计（0.05°）": {
        "key": "chirps_precip",
        "category": "climate",
        "scale": 5500,
        "bands_count": 1,
        "cloud": False,
        "desc": "长序列降水数据，常用于干旱监测和水文分析。",
    },
    "ERA5-Land 气温均值（0.1°）": {
        "key": "era5_temperature",
        "category": "climate",
        "scale": 11000,
        "bands_count": 1,
        "cloud": False,
        "desc": "再分析气象数据，覆盖温度等气候变量。",
    },
    "VIIRS 夜间灯光": {
        "key": "viirs_nightlight",
        "category": "nightlight",
        "scale": 500,
        "bands_count": 1,
        "cloud": False,
        "desc": "夜间灯光辐射强度，适合城市化与社会经济活动分析。",
    },
    "DMSP-OLS 夜间灯光": {
        "key": "dmsp_ols_nightlight",
        "category": "nightlight",
        "scale": 1000,
        "bands_count": 1,
        "cloud": False,
        "desc": "历史夜间灯光序列，适合长期时空变化对比。",
    },
}

CATALOG_SECTIONS = [
    ("optical", "光学遥感"),
    ("radar", "雷达与微波"),
    ("landcover", "土地覆盖"),
    ("climate", "气象与气候"),
    ("nightlight", "夜间灯光"),
]

BAND_OPTIONS: dict[str, list[str]] = {
    "landsat_c2_l2": [
        "SR_B1", "SR_B2", "SR_B3", "SR_B4", "SR_B5", "SR_B6", "SR_B7", "SR_B8", "SR_B9", "ST_B10", "ST_B11"
    ],
    "sentinel2_sr": [
        "B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8", "B8A", "B9", "B10", "B11", "B12"
    ],
    "modis_reflectance": ["sur_refl_b01", "sur_refl_b02", "sur_refl_b03", "sur_refl_b04", "sur_refl_b05", "sur_refl_b06", "sur_refl_b07"],
    "sentinel1_grd": ["VV", "VH"],
}

COMPOSITE_PRESETS: dict[str, dict[str, list[str]]] = {
    "landsat_c2_l2": {
        "真彩色": ["SR_B4", "SR_B3", "SR_B2"],
        "标准假彩色": ["SR_B5", "SR_B4", "SR_B3"],
        "短波红外假彩色": ["SR_B6", "SR_B5", "SR_B4"],
    },
    "sentinel2_sr": {
        "真彩色": ["B4", "B3", "B2"],
        "标准假彩色": ["B8", "B4", "B3"],
        "红边农业假彩色": ["B11", "B8", "B2"],
    },
    "modis_reflectance": {
        "真彩色": ["sur_refl_b01", "sur_refl_b04", "sur_refl_b03"],
        "标准假彩色": ["sur_refl_b02", "sur_refl_b01", "sur_refl_b04"],
    },
}

INDEX_PRESETS: dict[str, dict[str, list[str]]] = {
    "landsat_c2_l2": {
        "NDVI": ["SR_B5", "SR_B4"],
        "NDWI": ["SR_B3", "SR_B5"],
        "MNDWI": ["SR_B3", "SR_B6"],
        "NBR": ["SR_B5", "SR_B7"],
    },
    "sentinel2_sr": {
        "NDVI": ["B8", "B4"],
        "NDWI": ["B3", "B8"],
        "MNDWI": ["B3", "B11"],
        "NBR": ["B8", "B12"],
    },
    "modis_reflectance": {
        "NDVI": ["sur_refl_b02", "sur_refl_b01"],
        "NDWI": ["sur_refl_b04", "sur_refl_b02"],
    },
}

CHINA_BOUNDARY_PRESETS: dict[int, list[str]] = {
    1: [
        "Beijing",
        "Shanghai",
        "Guangdong",
        "Jiangsu",
        "Zhejiang",
        "Sichuan",
        "Hubei",
        "Shandong",
        "Henan",
        "Fujian",
    ],
    2: [
        "Beijing",
        "Shanghai",
        "Guangzhou",
        "Shenzhen",
        "Hangzhou",
        "Nanjing",
        "Wuhan",
        "Chengdu",
        "Qingdao",
        "Xiamen",
    ],
}

BOUNDARY_LEVELS = {
    0: "国家",
    1: "省级",
    2: "市县级",
}

PROVINCE_CN_TO_GAUL = {
    "北京市": "Beijing Shi",
    "天津市": "Tianjin Shi",
    "上海市": "Shanghai Shi",
    "重庆市": "Chongqing Shi",
    "河北省": "Hebei Sheng",
    "山西省": "Shanxi Sheng",
    "内蒙古自治区": "Nei Mongol Zizhiqu",
    "辽宁省": "Liaoning Sheng",
    "吉林省": "Jilin Sheng",
    "黑龙江省": "Heilongjiang Sheng",
    "江苏省": "Jiangsu Sheng",
    "浙江省": "Zhejiang Sheng",
    "安徽省": "Anhui Sheng",
    "福建省": "Fujian Sheng",
    "江西省": "Jiangxi Sheng",
    "山东省": "Shandong Sheng",
    "河南省": "Henan Sheng",
    "湖北省": "Hubei Sheng",
    "湖南省": "Hunan Sheng",
    "广东省": "Guangdong Sheng",
    "广西壮族自治区": "Guangxi Zhuangzu Zizhiqu",
    "海南省": "Hainan Sheng",
    "四川省": "Sichuan Sheng",
    "贵州省": "Guizhou Sheng",
    "云南省": "Yunnan Sheng",
    "西藏自治区": "Xizang Zizhiqu",
    "陕西省": "Shaanxi Sheng",
    "甘肃省": "Gansu Sheng",
    "青海省": "Qinghai Sheng",
    "宁夏回族自治区": "Ningxia Huizu Zizhiqu",
    "新疆维吾尔自治区": "Xinjiang Uygur Zizhiqu",
}

CITY_EN_TO_CN = {
    "Beijing Shi": "北京市",
    "Tianjin Shi": "天津市",
    "Shanghai Shi": "上海市",
    "Chongqing Shi": "重庆市",
    "Guangzhou Shi": "广州市",
    "Shenzhen Shi": "深圳市",
    "Hangzhou Shi": "杭州市",
    "Nanjing Shi": "南京市",
    "Wuhan Shi": "武汉市",
    "Chengdu Shi": "成都市",
    "Qingdao Shi": "青岛市",
    "Xiamen Shi": "厦门市",
    "Suzhou Shi": "苏州市",
    "Ningbo Shi": "宁波市",
    "Jinan Shi": "济南市",
    "Zhengzhou Shi": "郑州市",
    "Changsha Shi": "长沙市",
    "Xi'an Shi": "西安市",
    "Harbin Shi": "哈尔滨市",
    "Shenyang Shi": "沈阳市",
    "Kunming Shi": "昆明市",
    "Nanning Shi": "南宁市",
    "Fuzhou Shi": "福州市",
    "Hefei Shi": "合肥市",
}

CITY_CN_TO_EN = {v: k for k, v in CITY_EN_TO_CN.items()}


CARD_STYLE = """
QMainWindow {
    background: qlineargradient(
        x1: 0, y1: 0, x2: 1, y2: 1,
        stop: 0 rgba(246, 250, 255, 1.0),
        stop: 1 rgba(239, 246, 251, 1.0)
    );
}
QFrame#Card {
    border-radius: 20px;
    background-color: rgba(255, 255, 255, 0.84);
    border: 1px solid rgba(24, 56, 86, 0.14);
}
QListWidget {
    border: 1px solid rgba(24, 56, 86, 0.14);
    border-radius: 16px;
    padding: 6px;
    background-color: rgba(255, 255, 255, 0.68);
    font-size: 15px;
    color: rgb(28, 52, 78);
    font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", sans-serif;
}
QListWidget::item {
    border-radius: 10px;
    padding: 8px;
}
QListWidget::item:selected {
    background-color: rgba(21, 106, 186, 0.18);
    color: rgb(19, 77, 135);
}
QPushButton {
    border-radius: 12px;
    padding: 8px 14px;
    background-color: rgba(29, 122, 206, 0.95);
    color: white;
    font-weight: 600;
    font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", sans-serif;
}
QComboBox, QDateEdit, QSpinBox, QDoubleSpinBox, QTextEdit {
    border-radius: 10px;
    border: 1px solid rgba(40, 40, 50, 0.18);
    padding: 6px;
    background-color: rgba(255, 255, 255, 0.92);
    color: rgb(28, 52, 78);
    selection-background-color: rgba(21, 106, 186, 0.22);
    selection-color: rgb(17, 58, 98);
    font-family: "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", sans-serif;
}
QComboBox {
    padding-right: 28px;
}
QComboBox QAbstractItemView {
    background: rgba(255, 255, 255, 0.98);
    color: rgb(28, 52, 78);
    selection-background-color: rgba(21, 106, 186, 0.20);
    selection-color: rgb(17, 58, 98);
    border: 1px solid rgba(40, 40, 50, 0.18);
}
QComboBox::drop-down {
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 28px;
    border-left: 1px solid rgba(40, 40, 50, 0.14);
    background-color: rgba(236, 245, 252, 0.95);
    border-top-right-radius: 10px;
    border-bottom-right-radius: 10px;
}
QComboBox::down-arrow {
    image: none;
    width: 0;
    height: 0;
    border-left: 5px solid transparent;
    border-right: 5px solid transparent;
    border-top: 7px solid rgba(22, 93, 156, 0.95);
}
QLabel {
    color: rgb(24, 52, 82);
}
"""


class MainWindow(QMainWindow):
    task_status_signal = Signal(object)
    app_log_signal = Signal(str)

    def __init__(
        self,
        config: AppConfig,
        ee_client: EEClient,
        download_manager: DownloadManager,
    ) -> None:
        super().__init__()
        self.config = config
        self.ee_client = ee_client
        self.download_manager = download_manager
        self.thread_pool = QThreadPool.globalInstance()
        self._closing = False
        self._active_workers: set[Worker] = set()
        self.last_boundary_geometry: dict[str, Any] | None = None
        self.last_boundary_fc: Any | None = None
        self._task_started_at: dict[str, float] = {}
        self._historical_progress_rate: float | None = None
        self.city_cache: dict[str, list[str]] = {}
        self.catalog_controls: dict[str, dict[str, Any]] = {}
        self.catalog_progress_bars: list[QProgressBar] = []
        self.catalog_result_boxes: list[QTextEdit] = []

        self.setWindowTitle("地球引擎数据助手")
        self.resize(1240, 800)
        self.setStyleSheet(CARD_STYLE)

        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.task_status_signal.connect(self._on_task_status)
        self.app_log_signal.connect(self._append_app_log)

        self.sidebar = QListWidget()
        self.sidebar.setFixedWidth(220)
        self.sidebar.addItems(["行政区边界", "DEM 高程", "光学遥感", "雷达与微波", "土地覆盖", "气象与气候", "夜间灯光"])
        self.sidebar.currentRowChanged.connect(self._switch_page)

        self.stack = QStackedWidget()
        self.boundary_page = self._build_boundary_page()
        self.dem_page = self._build_dem_page()
        self.optical_page = self._build_catalog_page("光学遥感下载", "optical")
        self.radar_page = self._build_catalog_page("雷达与微波下载", "radar")
        self.landcover_page = self._build_catalog_page("土地覆盖下载", "landcover")
        self.climate_page = self._build_catalog_page("气象与气候下载", "climate")
        self.nightlight_page = self._build_catalog_page("夜间灯光下载", "nightlight")
        self.stack.addWidget(self._wrap_scroll_page(self.boundary_page))
        self.stack.addWidget(self._wrap_scroll_page(self.dem_page))
        self.stack.addWidget(self._wrap_scroll_page(self.optical_page))
        self.stack.addWidget(self._wrap_scroll_page(self.radar_page))
        self.stack.addWidget(self._wrap_scroll_page(self.landcover_page))
        self.stack.addWidget(self._wrap_scroll_page(self.climate_page))
        self.stack.addWidget(self._wrap_scroll_page(self.nightlight_page))

        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        row = QWidget()
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(10)
        row_layout.addWidget(self.sidebar)
        row_layout.addWidget(self.stack, 1)

        log_card, log_layout = self._card("运行日志")
        self.global_progress_label = QLabel("总体进度: 等待任务")
        self.global_progress_label.setStyleSheet("color: rgb(33, 79, 120);")
        log_layout.addWidget(self.global_progress_label)

        self.global_progress = QProgressBar()
        self.global_progress.setValue(0)
        self.global_progress.setFormat("%p%")
        log_layout.addWidget(self.global_progress)

        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(140)
        self.log_view.setPlaceholderText("任务详细日志会实时显示在这里。")
        log_layout.addWidget(self.log_view)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(row)
        splitter.addWidget(log_card)
        splitter.setStretchFactor(0, 8)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([560, 220])
        root.addWidget(splitter, 1)

        self.setCentralWidget(content)

        self.sidebar.setCurrentRow(0)
        self._init_menu()
        self._set_ui_enabled(False)
        self._init_earth_engine()

    def _wrap_scroll_page(self, page: QWidget) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(page)
        return scroll

    def _init_menu(self) -> None:
        reveal_action = QAction("选择下载目录", self)
        reveal_action.triggered.connect(self._choose_download_dir)
        self.menuBar().addAction(reveal_action)

    def _choose_download_dir(self) -> None:
        selected = QFileDialog.getExistingDirectory(self, "选择下载目录", str(self.config.downloads_dir))
        if selected:
            self.config.downloads_dir = Path(selected)
            self.status.showMessage(f"下载目录: {selected}", 3000)

    def _set_ui_enabled(self, enabled: bool) -> None:
        self.sidebar.setEnabled(enabled)
        self.stack.setEnabled(enabled)

    def _init_earth_engine(self) -> None:
        self.status.showMessage("正在初始化 Earth Engine...")
        self._append_app_log("启动应用，开始初始化 Earth Engine。")
        worker = Worker(self.ee_client.ensure_initialized, signal_parent=self)
        self._start_worker(worker, on_finished=self._on_init_done, on_error=self._on_init_error)

    def _start_worker(
        self,
        worker: Worker,
        *,
        on_finished: Callable[[Any], None] | None = None,
        on_error: Callable[[str], None] | None = None,
    ) -> None:
        self._active_workers.add(worker)

        def cleanup(*_: Any) -> None:
            self._active_workers.discard(worker)

        if on_finished is not None:
            worker.signals.finished.connect(on_finished)
        if on_error is not None:
            worker.signals.error.connect(on_error)

        worker.signals.finished.connect(cleanup)
        worker.signals.error.connect(cleanup)
        self.thread_pool.start(worker)

    def closeEvent(self, event: Any) -> None:
        self._closing = True
        # Let running worker tasks finish before window teardown to avoid
        # PySide/Shiboken object lifetime races that can crash the process.
        self.thread_pool.waitForDone(5000)
        self._active_workers.clear()
        super().closeEvent(event)

    def _on_init_done(self, info: Any) -> None:
        if self._closing:
            return
        project = getattr(info, "project", None) or "default"
        self.status.showMessage(f"Earth Engine 已就绪，项目: {project}")
        self._append_app_log(f"Earth Engine 连接成功，项目: {project}。")
        self._set_ui_enabled(True)

    def _on_init_error(self, err: str) -> None:
        if self._closing:
            return
        self.status.showMessage(f"初始化失败: {err}")
        self._append_app_log(f"Earth Engine 初始化失败: {err}")
        QMessageBox.warning(self, "初始化失败", err)

    def _append_app_log(self, message: str) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        self.log_view.append(f"[{now}] {message}")

    def _run_with_heartbeat(
        self,
        label: str,
        fn: Callable[[], Any],
        interval_sec: int = 120,
    ) -> Any:
        done = threading.Event()
        result_holder: dict[str, Any] = {}
        error_holder: dict[str, Exception] = {}

        def target() -> None:
            try:
                result_holder["value"] = fn()
            except Exception as exc:
                error_holder["error"] = exc
            finally:
                done.set()

        start = time.time()
        thread = threading.Thread(target=target, daemon=True)
        thread.start()

        while not done.wait(timeout=interval_sec):
            elapsed = int(time.time() - start)
            self.app_log_signal.emit(f"{label}进行中，已耗时 {elapsed} 秒。")

        thread.join()
        elapsed = int(time.time() - start)
        if "error" in error_holder:
            self.app_log_signal.emit(f"{label}失败，耗时 {elapsed} 秒。")
            raise error_holder["error"]

        self.app_log_signal.emit(f"{label}完成，耗时 {elapsed} 秒。")
        return result_holder.get("value")

    def _switch_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)

    def _card(self, title: str) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("Card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        label = QLabel(title)
        label.setStyleSheet(
            "font-size: 18px; font-weight: 650; color: rgb(19, 51, 80);"
            "font-family: 'PingFang SC', 'Hiragino Sans GB', 'Noto Sans CJK SC', sans-serif;"
        )
        layout.addWidget(label)
        return frame, layout

    def _build_boundary_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)

        query_card, query_layout = self._card("行政区边界检索")
        form = QFormLayout()
        self.boundary_dataset = QComboBox()
        self.boundary_dataset.addItems(["FAO/GAUL"])

        self.boundary_country = QLabel("中国")
        self.boundary_country.setStyleSheet(
            "padding: 6px 8px; color: rgb(26, 56, 88);"
            "font-family: 'PingFang SC', 'Hiragino Sans GB', 'Noto Sans CJK SC', sans-serif;"
        )

        self.boundary_province = QComboBox()
        self.boundary_province.addItems(["全国", *PROVINCE_CN_TO_GAUL.keys()])
        self.boundary_province.currentTextChanged.connect(self._on_boundary_province_changed)

        self.boundary_city = QComboBox()
        self.boundary_city.addItems(["全部（全省）"])
        self.boundary_city.setEnabled(False)
        self.boundary_city.setEditable(True)
        self.boundary_city.setMaxVisibleItems(40)

        self.boundary_export_format = QComboBox()
        self.boundary_export_format.addItems(["GeoJSON", "SHP (zip)"])

        form.addRow("数据集", self.boundary_dataset)
        form.addRow("国家", self.boundary_country)
        form.addRow("省级区划", self.boundary_province)
        form.addRow("市级区划", self.boundary_city)
        form.addRow("导出格式", self.boundary_export_format)
        query_layout.addLayout(form)

        run_btn = QPushButton("查询边界")
        run_btn.clicked.connect(self._run_boundary_query)
        query_layout.addWidget(run_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        export_btn = QPushButton("下载边界")
        export_btn.clicked.connect(self._run_boundary_export)
        query_layout.addWidget(export_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        self.boundary_result = QTextEdit()
        self.boundary_result.setReadOnly(True)
        self.boundary_result.setPlaceholderText("查询结果会显示在这里，可供 DEM 和影像直接复用。")
        query_layout.addWidget(self.boundary_result)

        col.addWidget(query_card)
        col.addStretch(1)
        return page

    def _build_dem_page(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)

        dem_card, dem_layout = self._card("DEM 高程下载")
        form = QFormLayout()
        self.dem_dataset = QComboBox()
        self.dem_dataset.addItems(["NASADEM（NASA/NASADEM_HGT/001）", "SRTM（USGS/SRTMGL1_003）", "ALOS World 3D（JAXA/ALOS/AW3D30/V4_1）"])
        self.dem_dataset.currentTextChanged.connect(self._on_dem_dataset_changed)

        self.dem_region_mode = QComboBox()
        self.dem_region_mode.addItems(["中国行政区划", "最近边界查询结果"])

        self.dem_province = QComboBox()
        self.dem_province.addItems(["全国", *PROVINCE_CN_TO_GAUL.keys()])
        self.dem_province.currentTextChanged.connect(self._on_dem_province_changed)

        self.dem_city = QComboBox()
        self.dem_city.addItems(["全部（全国）"])
        self.dem_city.setEnabled(False)
        self.dem_city.setEditable(True)
        self.dem_city.setMaxVisibleItems(40)

        self.dem_region_mode.currentTextChanged.connect(self._on_dem_region_mode_changed)

        self.dem_scale = QSpinBox()
        self.dem_scale.setRange(10, 1000)
        self.dem_scale.setValue(30)

        form.addRow("DEM 数据集", self.dem_dataset)
        form.addRow("区域来源", self.dem_region_mode)
        form.addRow("省级区划", self.dem_province)
        form.addRow("市级区划", self.dem_city)
        form.addRow("分辨率 (m)", self.dem_scale)

        self.dem_desc = QLabel()
        self.dem_desc.setWordWrap(True)
        self.dem_desc.setStyleSheet("color: rgb(68, 89, 112);")
        form.addRow("数据说明", self.dem_desc)
        dem_layout.addLayout(form)

        run_btn = QPushButton("下载 DEM")
        run_btn.clicked.connect(self._run_dem_job)
        dem_layout.addWidget(run_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        self.dem_result = QTextEdit()
        self.dem_result.setReadOnly(True)
        dem_layout.addWidget(self.dem_result)

        self._on_dem_dataset_changed(self.dem_dataset.currentText())
        self._on_dem_region_mode_changed()

        col.addWidget(dem_card)
        col.addStretch(1)
        return page

    def _datasets_for_category(self, category: str) -> list[str]:
        return [name for name, cfg in DATASET_CATALOG.items() if cfg["category"] == category]

    def _build_catalog_page(self, title: str, category: str) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)

        img_card, img_layout = self._card(title)
        form = QFormLayout()
        sensor_combo = QComboBox()
        sensor_combo.addItems(self._datasets_for_category(category))

        region_mode = QComboBox()
        region_mode.addItems(["中国行政区划", "最近边界查询结果"])

        province_combo = QComboBox()
        province_combo.addItems(["全国", *PROVINCE_CN_TO_GAUL.keys()])

        city_combo = QComboBox()
        city_combo.addItems(["全部（全国）"])
        city_combo.setEnabled(False)
        city_combo.setEditable(True)
        city_combo.setMaxVisibleItems(40)

        start_edit = QDateEdit()
        start_edit.setCalendarPopup(True)
        start_edit.setDate(QDate.currentDate().addDays(-30))

        end_edit = QDateEdit()
        end_edit.setCalendarPopup(True)
        end_edit.setDate(QDate.currentDate())

        cloud_spin = QDoubleSpinBox()
        cloud_spin.setRange(0.0, 100.0)
        cloud_spin.setDecimals(1)
        cloud_spin.setValue(20.0)

        scale_spin = QSpinBox()
        scale_spin.setRange(10, 20000)
        scale_spin.setValue(10)

        bands_label = QLabel()
        band_list = QListWidget()
        band_list.setFixedHeight(126)
        desc_box = QTextEdit()
        desc_box.setReadOnly(True)
        desc_box.setMinimumHeight(86)

        band_btn_row = QWidget()
        band_btn_layout = QHBoxLayout(band_btn_row)
        band_btn_layout.setContentsMargins(0, 0, 0, 0)
        band_btn_layout.setSpacing(8)
        select_all_btn = QPushButton("一键全选")
        select_none_btn = QPushButton("一键全不选")
        band_btn_layout.addWidget(select_all_btn)
        band_btn_layout.addWidget(select_none_btn)
        band_btn_layout.addStretch(1)

        compose_row = QWidget()
        compose_layout = QHBoxLayout(compose_row)
        compose_layout.setContentsMargins(0, 0, 0, 0)
        compose_layout.setSpacing(8)
        compose_true_btn = QPushButton("真彩色")
        compose_fcc_btn = QPushButton("标准假彩色")
        compose_swir_btn = QPushButton("短波/红边假彩色")
        compose_layout.addWidget(compose_true_btn)
        compose_layout.addWidget(compose_fcc_btn)
        compose_layout.addWidget(compose_swir_btn)
        compose_layout.addStretch(1)

        index_row = QWidget()
        index_layout = QHBoxLayout(index_row)
        index_layout.setContentsMargins(0, 0, 0, 0)
        index_layout.setSpacing(8)
        ndvi_btn = QPushButton("NDVI")
        ndwi_btn = QPushButton("NDWI")
        mndwi_btn = QPushButton("MNDWI")
        nbr_btn = QPushButton("NBR")
        clear_index_btn = QPushButton("清除指数")
        index_layout.addWidget(ndvi_btn)
        index_layout.addWidget(ndwi_btn)
        index_layout.addWidget(mndwi_btn)
        index_layout.addWidget(nbr_btn)
        index_layout.addWidget(clear_index_btn)
        index_layout.addStretch(1)

        index_state = QLabel("当前模式: 波段导出")
        index_state.setStyleSheet("color: rgb(33, 79, 120);")

        form.addRow("数据集", sensor_combo)
        form.addRow("区域来源", region_mode)
        form.addRow("省级区划", province_combo)
        form.addRow("市级区划", city_combo)
        form.addRow("开始日期", start_edit)
        form.addRow("结束日期", end_edit)
        form.addRow("云量阈值 (%)", cloud_spin)
        form.addRow("分辨率 (m)", scale_spin)
        form.addRow("波段数量", bands_label)
        form.addRow("波段勾选", band_list)
        form.addRow("波段快捷", band_btn_row)
        form.addRow("合成快捷", compose_row)
        form.addRow("指数快捷", index_row)
        form.addRow("指数状态", index_state)
        form.addRow("数据说明", desc_box)
        img_layout.addLayout(form)

        run_btn = QPushButton("下载影像")
        run_btn.clicked.connect(lambda: self._run_catalog_job(category))
        img_layout.addWidget(run_btn, alignment=Qt.AlignmentFlag.AlignLeft)

        result_box = QTextEdit()
        result_box.setReadOnly(True)
        img_layout.addWidget(result_box)

        self.catalog_controls[category] = {
            "sensor": sensor_combo,
            "region_mode": region_mode,
            "province": province_combo,
            "city": city_combo,
            "start": start_edit,
            "end": end_edit,
            "cloud": cloud_spin,
            "scale": scale_spin,
            "bands": bands_label,
            "band_list": band_list,
            "desc": desc_box,
            "index_mode": None,
            "index_state": index_state,
            "result": result_box,
        }
        self.catalog_result_boxes.append(result_box)

        band_list.itemChanged.connect(lambda _: self._update_catalog_checked_band_count(category))
        select_all_btn.clicked.connect(lambda: self._set_all_band_checks(category, Qt.CheckState.Checked))
        select_none_btn.clicked.connect(lambda: self._set_all_band_checks(category, Qt.CheckState.Unchecked))
        compose_true_btn.clicked.connect(lambda: self._apply_composite_preset(category, "真彩色"))
        compose_fcc_btn.clicked.connect(lambda: self._apply_composite_preset(category, "标准假彩色"))
        compose_swir_btn.clicked.connect(lambda: self._apply_composite_preset(category, "短波红外假彩色"))
        ndvi_btn.clicked.connect(lambda: self._apply_index_preset(category, "NDVI"))
        ndwi_btn.clicked.connect(lambda: self._apply_index_preset(category, "NDWI"))
        mndwi_btn.clicked.connect(lambda: self._apply_index_preset(category, "MNDWI"))
        nbr_btn.clicked.connect(lambda: self._apply_index_preset(category, "NBR"))
        clear_index_btn.clicked.connect(lambda: self._clear_index_mode(category))
        province_combo.currentTextChanged.connect(lambda p: self._on_catalog_province_changed(category, p))
        region_mode.currentTextChanged.connect(lambda _: self._on_catalog_region_mode_changed(category))
        sensor_combo.currentTextChanged.connect(lambda name: self._on_catalog_dataset_changed(category, name))
        self._on_catalog_region_mode_changed(category)
        self._on_catalog_dataset_changed(category, sensor_combo.currentText())

        col.addWidget(img_card)
        col.addStretch(1)
        return page

    def _on_boundary_province_changed(self, province_cn: str) -> None:
        self._refresh_city_combo(self.boundary_city, province_cn)

    def _region_names_for_level(self, level: int) -> list[str]:
        if level == 0:
            return ["中国"]
        return ["全部（全国）", *PROVINCE_CN_TO_GAUL.keys()]

    def _refresh_city_combo(self, combo: QComboBox, province_cn: str) -> None:
        combo.clear()
        if province_cn == "全国":
            combo.addItems(["全部（全国）"])
            combo.setEnabled(False)
            return

        combo.setEnabled(True)
        combo.addItems(["全部（全省）"])
        province_gaul = PROVINCE_CN_TO_GAUL.get(province_cn, province_cn)

        cities = self.city_cache.get(province_cn)
        if cities is None:
            try:
                cities = self.ee_client.list_cities_for_province(province_gaul)
            except Exception:
                cities = []
            self.city_cache[province_cn] = cities
        if cities:
            display_items = [self._city_en_to_display_name(name) for name in cities]
            combo.addItems(display_items)
        else:
            combo.addItems(["该省暂无市级数据"])

    @staticmethod
    def _city_en_to_display_name(city_en: str) -> str:
        if city_en in CITY_EN_TO_CN:
            return CITY_EN_TO_CN[city_en]
        if city_en in {"Name Unknown", "Unknown", "NAME UNKNOWN"}:
            return "未知地名"
        return city_en

    @staticmethod
    def _city_display_to_query_name(city_display: str) -> str:
        city_display = city_display.strip()
        if city_display in {"", "全部（全省）", "全部（全国）", "未知地名"}:
            return ""
        if city_display in CITY_CN_TO_EN:
            return CITY_CN_TO_EN[city_display]
        return city_display

    @staticmethod
    def _to_ee_boundary_name(display_name: str) -> str:
        if display_name in {"", "全部（全国）", "中国"}:
            return ""
        if display_name.endswith("市"):
            return display_name[:-1]
        return PROVINCE_CN_TO_GAUL.get(display_name, display_name)

    def _on_catalog_province_changed(self, category: str, province_cn: str) -> None:
        controls = self.catalog_controls[category]
        self._refresh_city_combo(controls["city"], province_cn)

    def _on_catalog_region_mode_changed(self, category: str) -> None:
        controls = self.catalog_controls[category]
        use_admin = controls["region_mode"].currentText() == "中国行政区划"
        controls["province"].setEnabled(use_admin)
        controls["city"].setEnabled(use_admin and controls["province"].currentText() != "全国")
        if use_admin:
            self._refresh_city_combo(controls["city"], controls["province"].currentText())

    def _on_dem_province_changed(self, province_cn: str) -> None:
        self._refresh_city_combo(self.dem_city, province_cn)

    def _on_dem_region_mode_changed(self) -> None:
        use_admin = self.dem_region_mode.currentText() == "中国行政区划"
        self.dem_province.setEnabled(use_admin)
        self.dem_city.setEnabled(use_admin and self.dem_province.currentText() != "全国")
        if use_admin:
            self._refresh_city_combo(self.dem_city, self.dem_province.currentText())

    def _selected_band_keys(self, band_list: QListWidget) -> list[str]:
        selected: list[str] = []
        for i in range(band_list.count()):
            item = band_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                selected.append(item.data(Qt.ItemDataRole.UserRole) or item.text())
        return selected

    def _update_catalog_checked_band_count(self, category: str) -> None:
        controls = self.catalog_controls[category]
        selected = self._selected_band_keys(controls["band_list"])
        controls["bands"].setText(str(len(selected)))

    def _on_catalog_dataset_changed(self, category: str, preset_name: str) -> None:
        controls = self.catalog_controls[category]
        preset = DATASET_CATALOG[preset_name]
        controls["scale"].setValue(preset["scale"])
        controls["cloud"].setEnabled(True)
        if preset["cloud"]:
            controls["cloud"].setToolTip("当前数据集支持云量阈值过滤。")
        else:
            controls["cloud"].setToolTip("当前数据集通常不使用云量阈值，此参数会被忽略。")
        controls["desc"].setText(preset["desc"])

        band_list: QListWidget = controls["band_list"]
        band_list.clear()
        dataset_key = preset["key"]
        options = BAND_OPTIONS.get(dataset_key, [])
        for band in options:
            item = QListWidgetItem(band)
            item.setData(Qt.ItemDataRole.UserRole, band)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            band_list.addItem(item)

        checked_count = len(options) if options else int(preset["bands_count"])
        controls["bands"].setText(str(checked_count))
        controls["index_mode"] = None
        controls["index_state"].setText("当前模式: 波段导出")
        controls["desc"].setPlainText(preset["desc"])

    def _set_all_band_checks(self, category: str, state: Qt.CheckState) -> None:
        controls = self.catalog_controls[category]
        band_list: QListWidget = controls["band_list"]
        for i in range(band_list.count()):
            band_list.item(i).setCheckState(state)

    def _check_bands(self, category: str, bands: list[str]) -> None:
        controls = self.catalog_controls[category]
        band_list: QListWidget = controls["band_list"]
        target = set(bands)
        for i in range(band_list.count()):
            item = band_list.item(i)
            key = item.data(Qt.ItemDataRole.UserRole) or item.text()
            item.setCheckState(Qt.CheckState.Checked if key in target else Qt.CheckState.Unchecked)

    def _apply_composite_preset(self, category: str, preset_name: str) -> None:
        controls = self.catalog_controls[category]
        dataset_title = controls["sensor"].currentText()
        dataset_key = DATASET_CATALOG[dataset_title]["key"]
        options = COMPOSITE_PRESETS.get(dataset_key, {})

        bands = options.get(preset_name)
        if not bands and preset_name == "短波红外假彩色":
            bands = options.get("红边农业假彩色")
        if not bands:
            self._append_app_log(f"当前数据集不支持 {preset_name} 快捷合成。")
            return

        self._check_bands(category, bands)
        controls["index_mode"] = None
        controls["index_state"].setText(f"当前模式: {preset_name}（波段合成）")

    def _apply_index_preset(self, category: str, index_name: str) -> None:
        controls = self.catalog_controls[category]
        dataset_title = controls["sensor"].currentText()
        dataset_key = DATASET_CATALOG[dataset_title]["key"]
        bands = INDEX_PRESETS.get(dataset_key, {}).get(index_name)
        if not bands:
            self._append_app_log(f"当前数据集不支持 {index_name} 指数辅助波段。")
            return

        self._check_bands(category, bands)
        controls["index_mode"] = index_name
        controls["index_state"].setText(f"当前模式: 指数波段辅助 {index_name}")

    def _clear_index_mode(self, category: str) -> None:
        controls = self.catalog_controls[category]
        controls["index_mode"] = None
        controls["index_state"].setText("当前模式: 波段导出")

    def _on_dem_dataset_changed(self, dataset_name: str) -> None:
        if "NASADEM" in dataset_name:
            self.dem_desc.setText("NASADEM：常用全球高程模型，适合基础地形分析。")
            self.dem_scale.setValue(30)
            return
        if "SRTM" in dataset_name:
            self.dem_desc.setText("SRTM：应用广泛的全球 DEM，常用于坡度坡向和地形起伏分析。")
            self.dem_scale.setValue(30)
            return
        self.dem_desc.setText("ALOS World 3D：30 米高程数据，适合精细地形与流域分析。")
        self.dem_scale.setValue(30)

    @staticmethod
    def _dem_dataset_to_asset(display_name: str) -> str:
        if "NASADEM" in display_name:
            return "NASA/NASADEM_HGT/001"
        if "SRTM" in display_name:
            return "USGS/SRTMGL1_003"
        return "JAXA/ALOS/AW3D30/V4_1"

    def _resolve_region(self, region_name: str) -> dict[str, Any]:
        if region_name == "最近边界查询结果":
            if not self.last_boundary_geometry:
                raise ValueError("请先在行政区页面查询边界，或改选常用区域。")
            return self.last_boundary_geometry
        return REGION_PRESETS[region_name]

    def _resolve_catalog_region(self, region_mode: str, province_cn: str, city_name: str) -> dict[str, Any]:
        if region_mode == "最近边界查询结果":
            if not self.last_boundary_geometry:
                raise ValueError("请先在行政区页面查询边界。")
            return self.last_boundary_geometry

        if province_cn == "全国":
            return REGION_PRESETS["中国（全国）"]

        province_gaul = PROVINCE_CN_TO_GAUL.get(province_cn, province_cn)
        city_query = self._city_display_to_query_name(city_name)
        if city_query:
            level = 2
            query_name = city_query
        else:
            level = 1
            query_name = province_gaul

        fc = self.ee_client.search_boundaries(
            BoundaryQuery(
                dataset="FAO/GAUL",
                name=query_name,
                country="China",
                admin_level=level,
                province=province_gaul,
            )
        )
        size = fc.size().getInfo()
        if size == 0:
            raise ValueError("未找到对应区域，请检查名称。")
        return fc.first().getInfo().get("geometry")

    def _run_boundary_query(self) -> None:
        province_cn = self.boundary_province.currentText()
        city_display = self.boundary_city.currentText().strip()
        city_name = self._city_display_to_query_name(city_display)

        if province_cn == "全国":
            level = 0
            query_name = ""
            province_gaul = None
        else:
            province_gaul = PROVINCE_CN_TO_GAUL.get(province_cn, province_cn)
            if city_name and city_name != "全部（全省）":
                level = 2
                query_name = city_name
            else:
                level = 1
                query_name = province_gaul

        self._append_app_log(
            f"提交边界查询: 中国 -> {province_cn} -> {city_display or '全部'}"
        )

        query = BoundaryQuery(
            dataset=self.boundary_dataset.currentText(),
            name=query_name,
            country="China",
            admin_level=level,
            province=province_gaul,
        )
        worker = Worker(self.ee_client.search_boundaries, query, signal_parent=self)
        self._start_worker(
            worker,
            on_finished=self._on_boundary_done,
            on_error=lambda err: self.boundary_result.setText(err),
        )

    def _on_boundary_done(self, fc: Any) -> None:
        if self._closing:
            return
        size = fc.size().getInfo()
        if size == 0:
            self.last_boundary_geometry = None
            self.last_boundary_fc = None
            self.boundary_result.setText("未找到匹配的行政区。")
            self._append_app_log("边界查询完成，结果为空。")
            return

        first = fc.first().getInfo()
        self.last_boundary_fc = fc
        self.last_boundary_geometry = first.get("geometry")
        self.boundary_result.setText(
            "查询成功\n"
            f"匹配数量: {size}\n"
            f"当前层级: {BOUNDARY_LEVELS.get(level := (0 if self.boundary_province.currentText() == '全国' else (2 if self.boundary_city.currentText() not in {'', '全部（全省）'} else 1)), '未知')}\n"
            "你现在可以在 DEM/影像页面的区域选择“最近边界查询结果”。"
        )
        self._append_app_log(f"边界查询成功，匹配 {size} 条。")

    def _run_boundary_export(self) -> None:
        if self.last_boundary_fc is None:
            self.boundary_result.setText("请先查询边界，再进行下载。")
            self._append_app_log("边界下载取消：尚未有可下载的查询结果。")
            return

        export_format = self.boundary_export_format.currentText()
        boundary_fc = self.last_boundary_fc
        province_cn = self.boundary_province.currentText()
        city_name = self.boundary_city.currentText()
        self._append_boundary_log(f"开始下载边界，格式: {export_format}")
        self._append_app_log(f"开始边界导出，格式={export_format}。")

        worker = Worker(
            self._boundary_export_pipeline,
            boundary_fc,
            export_format,
            province_cn,
            city_name,
            signal_parent=self,
        )
        self._start_worker(worker, on_finished=self._on_boundary_export_done, on_error=self._on_boundary_export_error)

    @staticmethod
    def _slug(text: str) -> str:
        return "".join(ch for ch in text.replace(" ", "_") if ch.isalnum() or ch in "_-" or ("\u4e00" <= ch <= "\u9fff"))

    def _boundary_export_pipeline(self, fc: Any, export_format: str, province_cn: str, city_name: str) -> str:
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        province_tag = "全国" if province_cn == "全国" else province_cn
        city_tag = "全部" if city_name in {"", "全部（全省）", "全部（全国）"} else city_name
        base_name = f"boundary-中国-{province_tag}-{city_tag}-{ts}"
        base_name = self._slug(base_name)

        if export_format == "GeoJSON":
            target = self.config.downloads_dir / f"{base_name}.geojson"
            path = self.ee_client.download_boundary_geojson(fc, target)
            return str(path)

        target = self.config.downloads_dir / f"{base_name}.zip"
        try:
            path = self.ee_client.download_boundary_shp(fc, target)
            return str(path)
        except Exception as exc:
            fallback = self.config.downloads_dir / f"{base_name}.geojson"
            path = self.ee_client.download_boundary_geojson(fc, fallback)
            return f"SHP 导出失败，已自动回退为 GeoJSON。原因: {exc}\n输出文件: {path}"

    def _on_boundary_export_done(self, path: str) -> None:
        if self._closing:
            return
        self._append_boundary_log("边界下载完成")
        self.boundary_result.append(f"输出文件: {path}")
        self._append_app_log(f"边界导出完成，文件已保存到: {path}")

    def _on_boundary_export_error(self, err: str) -> None:
        if self._closing:
            return
        self._append_boundary_log(f"边界下载失败: {err}")
        self._append_app_log(f"边界导出失败: {err}")

    def _append_boundary_log(self, message: str) -> None:
        now = datetime.now().strftime("%H:%M:%S")
        self.boundary_result.append(f"[{now}] {message}")

    def _run_dem_job(self) -> None:
        dataset = self._dem_dataset_to_asset(self.dem_dataset.currentText())
        region_mode = self.dem_region_mode.currentText()
        province_cn = self.dem_province.currentText()
        city_name = self.dem_city.currentText()
        scale = self.dem_scale.value()

        self._append_app_log(
            f"提交 DEM 任务: 数据集={dataset}, 区域={region_mode}/{province_cn}-{city_name}, 分辨率={scale}m"
        )

        worker = Worker(
            self._dem_pipeline,
            dataset,
            region_mode,
            province_cn,
            city_name,
            scale,
            signal_parent=self,
        )
        self._start_worker(
            worker,
            on_finished=lambda result: self.dem_result.setText(str(result)),
            on_error=lambda err: self.dem_result.setText(err),
        )

    def _run_catalog_job(self, category: str) -> None:
        controls = self.catalog_controls[category]
        region_mode = controls["region_mode"].currentText()
        province_cn = controls["province"].currentText()
        city_name = controls["city"].currentText()
        preset_name = controls["sensor"].currentText()
        dataset_key = DATASET_CATALOG[preset_name]["key"]
        start_date = controls["start"].date().toPython()
        end_date = controls["end"].date().toPython()
        cloud_pct = controls["cloud"].value()
        scale = controls["scale"].value()
        selected_bands = self._selected_band_keys(controls["band_list"])
        index_mode = controls["index_mode"]
        city_label = city_name if city_name not in {"", "全部（全省）", "全部（全国）"} else "全部"
        region_label = f"{province_cn}-{city_label}" if region_mode == "中国行政区划" else "最近边界查询结果"

        self._append_app_log(
            "提交影像任务: "
            f"分类={category}, 数据源={preset_name}, 区域={region_label}, "
            f"时间={start_date}~{end_date}, 云量<={cloud_pct}%, 分辨率={scale}m, 波段数={len(selected_bands) if selected_bands else '默认'}, 指数={index_mode or '无'}"
        )

        worker = Worker(
            self._imagery_pipeline,
            category,
            region_mode,
            province_cn,
            city_name,
            dataset_key,
            preset_name,
            start_date,
            end_date,
            cloud_pct,
            scale,
            selected_bands,
            index_mode,
            signal_parent=self,
        )
        self._start_worker(
            worker,
            on_finished=lambda result: controls["result"].setText(str(result)),
            on_error=lambda err: controls["result"].setText(err),
        )

    def _dem_pipeline(self, dataset: str, region_mode: str, province_cn: str, city_name: str, scale: int) -> dict[str, Any]:
        self.app_log_signal.emit("DEM: 解析区域。")
        region = self._resolve_catalog_region(region_mode, province_cn, city_name)
        query = DemQuery(
            dataset=dataset,
            region_geometry=region,
            scale=scale,
        )
        self.app_log_signal.emit("DEM: 构建高程影像。")
        image = self.ee_client.build_dem(query)
        request = RasterExportRequest(
            data_type=DataType.DEM,
            dataset=query.dataset,
            region=query.region_geometry,
            scale=query.scale,
            bands=1,
            filename_prefix="dem",
            region_label=("最近边界" if region_mode == "最近边界查询结果" else f"{province_cn}-{city_name}"),
            date_range_label="na",
            process_label="elevation",
        )
        plan = self.download_manager.plan_export(request)
        self.app_log_signal.emit(
            f"DEM: 导出策略={plan.strategy}, 预估大小={plan.estimated_bytes} 字节, 文件名={plan.filename}"
        )
        status = self.download_manager.execute(
            image,
            plan,
            self.config.drive_folder,
            lambda s: self.task_status_signal.emit(s),
        )
        self.app_log_signal.emit("DEM: 下载流程结束。")
        return {"plan": asdict(plan), "status": asdict(status)}

    def _imagery_pipeline(
        self,
        category: str,
        region_mode: str,
        province_cn: str,
        city_name: str,
        dataset_key: str,
        dataset_title: str,
        start_date: Any,
        end_date: Any,
        cloud_pct: float,
        scale: int,
        selected_bands: list[str],
        index_mode: str | None,
    ) -> dict[str, Any]:
        self.app_log_signal.emit("影像: 解析区域。")
        region = self._resolve_catalog_region(region_mode, province_cn, city_name)
        self.app_log_signal.emit("影像: 开始执行集合过滤、云掩膜与合成。")
        image = self._run_with_heartbeat(
            "遥感影像计算",
            lambda: self.ee_client.build_catalog_image(
                dataset_key=dataset_key,
                region_geometry=region,
                start_date=start_date.isoformat(),
                end_date=end_date.isoformat(),
                cloud_pct=cloud_pct,
                selected_bands=selected_bands,
                index_name=index_mode,
            ),
            interval_sec=120,
        )
        image_bands = image.bandNames().getInfo() or []
        band_count = max(len(image_bands), 1)
        region_label = "最近边界" if region_mode == "最近边界查询结果" else (
            "中国全国" if province_cn == "全国" else f"{province_cn}-{city_name if city_name and city_name not in {'全部（全省）', '全部（全国）'} else '全部'}"
        )
        process_label = (index_mode or "bands")
        request = RasterExportRequest(
            data_type=DataType.IMAGERY,
            dataset=dataset_key,
            region=region,
            scale=scale,
            bands=band_count,
            filename_prefix="imagery",
            region_label=region_label,
            date_range_label=f"{start_date.isoformat()}_{end_date.isoformat()}",
            process_label=process_label,
        )
        plan = self.download_manager.plan_export(request)
        self.app_log_signal.emit(
            f"影像: 导出策略={plan.strategy}, 预估大小={plan.estimated_bytes} 字节, 文件名={plan.filename}"
        )
        status = self._run_with_heartbeat(
            "遥感影像导出与下载",
            lambda: self.download_manager.execute(
                image,
                plan,
                self.config.drive_folder,
                lambda s: self.task_status_signal.emit(s),
            ),
            interval_sec=120,
        )
        self.app_log_signal.emit("影像: 下载流程结束。")
        return {"plan": asdict(plan), "status": asdict(status)}

    def _on_task_status(self, status: TaskStatus) -> None:
        if self._closing:
            return
        now = time.time()
        if status.id not in self._task_started_at:
            self._task_started_at[status.id] = now

        started_at = self._task_started_at[status.id]
        elapsed = max(now - started_at, 0.0)
        pct = int(max(0.0, min(status.progress, 1.0)) * 100)
        self.global_progress.setValue(pct)
        eta_text = "预计剩余 --"

        if 0.02 <= status.progress < 1.0 and elapsed >= 2.0:
            observed_rate = status.progress / elapsed
            if self._historical_progress_rate is None:
                blended_rate = observed_rate
            else:
                blended_rate = 0.65 * observed_rate + 0.35 * self._historical_progress_rate

            if blended_rate > 1e-6:
                eta_sec = int((1.0 - status.progress) / blended_rate)
                eta_text = f"预计剩余 {self._format_seconds(eta_sec)}"

        self.global_progress_label.setText(
            f"总体进度: {pct}% | {status.phase} | 已耗时 {self._format_seconds(int(elapsed))} | {eta_text}"
        )
        self.status.showMessage(f"{status.phase}: {status.message}")
        self._append_app_log(f"任务状态更新: phase={status.phase}, progress={pct}%, message={status.message}")

        if status.phase in {TaskPhase.COMPLETED.value, TaskPhase.FAILED.value}:
            total = max(time.time() - started_at, 1.0)
            final_rate = max(min(status.progress, 1.0), 0.01) / total
            if self._historical_progress_rate is None:
                self._historical_progress_rate = final_rate
            else:
                self._historical_progress_rate = 0.6 * self._historical_progress_rate + 0.4 * final_rate
            self._task_started_at.pop(status.id, None)

            if status.phase == TaskPhase.COMPLETED.value:
                self.global_progress_label.setText(
                    f"总体进度: 100% | completed | 总耗时 {self._format_seconds(int(total))}"
                )
            else:
                self.global_progress_label.setText(
                    f"总体进度: {pct}% | failed | 已耗时 {self._format_seconds(int(total))}"
                )

        if status.local_path:
            msg = f"下载完成: {status.local_path}"
            self.dem_result.setText(msg)
            for result_box in self.catalog_result_boxes:
                result_box.setText(msg)

    @staticmethod
    def _format_seconds(seconds: int) -> str:
        sec = max(int(seconds), 0)
        h, rem = divmod(sec, 3600)
        m, s = divmod(rem, 60)
        if h > 0:
            return f"{h:02d}:{m:02d}:{s:02d}"
        return f"{m:02d}:{s:02d}"
