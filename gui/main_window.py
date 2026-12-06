"""The single-screen PySide6 interface for WiFi Lab."""

from __future__ import annotations

import logging
import math
from pathlib import Path
import time
from typing import Callable

from PySide6.QtCore import QThread, QTimer, Qt
from PySide6.QtGui import QCloseEvent, QIcon
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.adapter import AdapterManager
from core.configuration import AppConfig
from core.lab_controller import LabController
from core.models import (
    AdapterInfo,
    ApplicationState,
    DeviceStatus,
    LabOperationResult,
    WiFiNetwork,
)
from core.scanner import NetworkScanner
from .workers import TaskWorker


class MainWindow(QMainWindow):
    def __init__(
        self,
        config: AppConfig,
        *,
        adapter_manager: AdapterManager | None = None,
        scanner: NetworkScanner | None = None,
        controller: LabController | None = None,
        asset_directory: Path | None = None,
        logger: logging.Logger | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self._logger = logger or logging.getLogger(__name__)
        self._adapter_manager = adapter_manager or AdapterManager(
            config.preferred_monitor_interface,
            config.preferred_monitor_backend,
            logger=self._logger,
        )
        self._scanner = scanner or NetworkScanner(
            config.scan_timeout_seconds, logger=self._logger
        )
        self._controller = controller or LabController(
            config.lab_network, config.controller, logger=self._logger
        )
        self._asset_directory = asset_directory or Path(__file__).resolve().parents[1] / "assets"

        self._state = ApplicationState.STARTING
        self._adapter: AdapterInfo | None = None
        self._networks: list[WiFiNetwork] = []
        self._selected_network: WiFiNetwork | None = None
        self._device_status = DeviceStatus.UNKNOWN
        self._operation_busy = False
        self._demo_active = False
        self._deadline = 0.0
        self._threads: set[QThread] = set()
        self._workers: dict[QThread, TaskWorker] = {}
        self._status_check_bssid = ""
        self._pending_close = False
        self._allow_close = False

        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(250)
        self._countdown_timer.timeout.connect(self._update_countdown)

        self._build_ui()
        icon_path = self._asset_directory / "icon.png"
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setWindowTitle(config.application_name)
        self.resize(config.window_width, config.window_height)
        self.setMinimumSize(680, 600)
        self._apply_state()
        QTimer.singleShot(0, self._detect_adapter)

    def _build_ui(self) -> None:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        scroll.setWidget(content)
        self.setCentralWidget(scroll)

        root = QVBoxLayout(content)
        root.setContentsMargins(28, 24, 28, 28)
        root.setSpacing(16)

        title = QLabel(self.config.application_name)
        title.setObjectName("Title")
        subtitle = QLabel("Controlled wireless security demonstration")
        subtitle.setObjectName("Subtitle")
        root.addWidget(title)
        root.addWidget(subtitle)

        root.addWidget(self._build_adapter_panel())
        root.addWidget(self._build_discovery_panel(), 1)
        root.addWidget(self._build_details_panel())
        root.addWidget(self._build_controls_panel())
        root.addWidget(self._build_status_panel())

    def _panel(self) -> tuple[QFrame, QVBoxLayout]:
        panel = QFrame()
        panel.setObjectName("Panel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        return panel, layout

    def _build_adapter_panel(self) -> QFrame:
        panel, layout = self._panel()
        row = QHBoxLayout()
        text_column = QVBoxLayout()
        text_column.setSpacing(2)
        self.adapter_title = QLabel("Checking adapter…")
        self.adapter_title.setObjectName("SectionTitle")
        self.adapter_detail = QLabel("Detecting wireless interfaces")
        self.adapter_detail.setObjectName("Muted")
        self.adapter_detail.setWordWrap(True)
        text_column.addWidget(self.adapter_title)
        text_column.addWidget(self.adapter_detail)
        self.adapter_badge = QLabel("STARTING")
        self.adapter_badge.setObjectName("StatusPill")
        self.adapter_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addLayout(text_column, 1)
        row.addWidget(self.adapter_badge)
        layout.addLayout(row)
        return panel

    def _build_discovery_panel(self) -> QFrame:
        panel, layout = self._panel()
        heading = QHBoxLayout()
        label_column = QVBoxLayout()
        label_column.setSpacing(2)
        section = QLabel("Available networks")
        section.setObjectName("SectionTitle")
        self.network_count = QLabel("No scan yet")
        self.network_count.setObjectName("Muted")
        label_column.addWidget(section)
        label_column.addWidget(self.network_count)
        self.scan_button = QPushButton("Scan Wi-Fi Networks")
        self.scan_button.setObjectName("PrimaryButton")
        self.scan_button.setMinimumHeight(42)
        self.scan_button.clicked.connect(self._start_scan)
        heading.addLayout(label_column, 1)
        heading.addWidget(self.scan_button)
        layout.addLayout(heading)

        self.scan_progress = QProgressBar()
        self.scan_progress.setRange(0, 0)
        self.scan_progress.setTextVisible(False)
        self.scan_progress.setFixedHeight(4)
        self.scan_progress.hide()
        layout.addWidget(self.scan_progress)

        self.network_table = QTableWidget(0, 4)
        self.network_table.setHorizontalHeaderLabels(
            ["Network", "Channel", "Signal", "Security"]
        )
        self.network_table.verticalHeader().setVisible(False)
        self.network_table.setShowGrid(False)
        self.network_table.setAlternatingRowColors(True)
        self.network_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.network_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.network_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.network_table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.network_table.setMinimumHeight(210)
        self.network_table.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        header = self.network_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in range(1, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.network_table.itemSelectionChanged.connect(self._network_selected)
        layout.addWidget(self.network_table, 1)
        return panel

    def _build_details_panel(self) -> QFrame:
        panel, layout = self._panel()
        top = QHBoxLayout()
        self.selected_name = QLabel("Select a network")
        self.selected_name.setObjectName("SectionTitle")
        self.authorized_badge = QLabel("AUTHORIZED LAB NETWORK")
        self.authorized_badge.setObjectName("AuthorizedPill")
        self.authorized_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.authorized_badge.hide()
        top.addWidget(self.selected_name, 1)
        top.addWidget(self.authorized_badge)
        layout.addLayout(top)

        self.selected_description = QLabel(
            "Choose any row to view access-point information."
        )
        self.selected_description.setObjectName("Muted")
        self.selected_description.setWordWrap(True)
        layout.addWidget(self.selected_description)

        grid = QGridLayout()
        grid.setHorizontalSpacing(28)
        grid.setVerticalSpacing(5)
        self.bssid_value = self._add_detail(grid, 0, 0, "BSSID")
        self.channel_value = self._add_detail(grid, 0, 1, "Channel")
        self.security_value = self._add_detail(grid, 1, 0, "Security")
        self.signal_value = self._add_detail(grid, 1, 1, "Signal strength")
        layout.addLayout(grid)
        return panel

    @staticmethod
    def _add_detail(
        grid: QGridLayout, row: int, column: int, name: str
    ) -> QLabel:
        container = QVBoxLayout()
        container.setSpacing(1)
        label = QLabel(name)
        label.setObjectName("DetailLabel")
        value = QLabel("—")
        value.setObjectName("DetailValue")
        value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        container.addWidget(label)
        container.addWidget(value)
        grid.addLayout(container, row, column)
        return value

    def _build_controls_panel(self) -> QFrame:
        panel, layout = self._panel()
        section = QLabel("Demonstration controls")
        section.setObjectName("SectionTitle")
        layout.addWidget(section)

        info = QHBoxLayout()
        device_column = QVBoxLayout()
        device_label = QLabel("Test device")
        device_label.setObjectName("DetailLabel")
        self.device_value = QLabel(self.config.lab_network.device_name)
        self.device_value.setObjectName("DetailValue")
        device_column.addWidget(device_label)
        device_column.addWidget(self.device_value)
        connection_column = QVBoxLayout()
        connection_label = QLabel("Connection")
        connection_label.setObjectName("DetailLabel")
        self.connection_value = QLabel(DeviceStatus.UNKNOWN.value)
        self.connection_value.setObjectName("DetailValue")
        connection_column.addWidget(connection_label)
        connection_column.addWidget(self.connection_value)
        countdown_column = QVBoxLayout()
        countdown_label = QLabel("Automatic restoration")
        countdown_label.setObjectName("DetailLabel")
        self.countdown_value = QLabel("—")
        self.countdown_value.setObjectName("Countdown")
        countdown_column.addWidget(countdown_label)
        countdown_column.addWidget(self.countdown_value)
        info.addLayout(device_column, 1)
        info.addLayout(connection_column, 1)
        info.addLayout(countdown_column)
        layout.addLayout(info)

        buttons = QHBoxLayout()
        self.disconnect_button = QPushButton("Disconnect")
        self.disconnect_button.setObjectName("DangerButton")
        self.disconnect_button.setMinimumHeight(44)
        self.disconnect_button.clicked.connect(self._disconnect)
        self.restore_button = QPushButton("Restore now")
        self.restore_button.setObjectName("RestoreButton")
        self.restore_button.setMinimumHeight(44)
        self.restore_button.clicked.connect(lambda: self._begin_restore(automatic=False))
        buttons.addWidget(self.disconnect_button)
        buttons.addWidget(self.restore_button)
        layout.addLayout(buttons)
        return panel

    def _build_status_panel(self) -> QFrame:
        panel, layout = self._panel()
        label = QLabel("Status")
        label.setObjectName("DetailLabel")
        self.status_message = QLabel("Starting WiFi Lab…")
        self.status_message.setObjectName("StatusMessage")
        self.status_message.setWordWrap(True)
        layout.addWidget(label)
        layout.addWidget(self.status_message)
        return panel

    def _detect_adapter(self) -> None:
        self._operation_busy = True
        self._state = ApplicationState.STARTING
        self._set_status("Detecting wireless interfaces…")
        self._apply_state()
        self._start_task(
            self._adapter_manager.detect,
            self._adapter_detected,
            self._adapter_detection_failed,
        )

    def _adapter_detected(self, result: object) -> None:
        self._operation_busy = False
        self._adapter = result if isinstance(result, AdapterInfo) else None
        if self._adapter is None:
            self._adapter_detection_failed("Adapter detection returned no result.")
            return
        self.adapter_title.setText(self._adapter.status_title)
        self.adapter_detail.setText(self._adapter.explanation)
        if self._adapter.can_scan:
            mode = self._adapter.mode.capitalize()
            self.adapter_badge.setText(f"{self._adapter.name} · {mode}")
            self.adapter_badge.setProperty("ready", True)
            self._state = ApplicationState.READY
            self._set_status("Ready. Select Scan Wi-Fi Networks to begin.")
        else:
            self.adapter_badge.setText(self._adapter.name or "NOT FOUND")
            self.adapter_badge.setProperty("ready", False)
            self._state = ApplicationState.ERROR
            self._set_status(self._adapter.explanation, error=True)
        self._refresh_style(self.adapter_badge)
        self._apply_state()

    def _adapter_detection_failed(self, message: str) -> None:
        self._operation_busy = False
        self._state = ApplicationState.ERROR
        self.adapter_title.setText("Adapter unavailable")
        self.adapter_detail.setText(message)
        self.adapter_badge.setText("ERROR")
        self.adapter_badge.setProperty("ready", False)
        self._refresh_style(self.adapter_badge)
        self._set_status(message, error=True)
        self._apply_state()

    def _start_scan(self) -> None:
        if not self._adapter or not self._adapter.can_scan or self._operation_busy:
            return
        self._operation_busy = True
        self._state = ApplicationState.SCANNING
        self._selected_network = None
        self._networks = []
        self.network_table.clearSelection()
        self.network_table.setRowCount(0)
        self.network_count.setText("Scanning…")
        self._clear_details()
        self._set_status(
            f"Scanning with {self._adapter.name}. This may take up to "
            f"{self.config.scan_timeout_seconds} seconds…"
        )
        self._apply_state()
        self._start_task(
            lambda: self._scanner.scan(self._adapter),
            self._scan_completed,
            self._scan_failed,
        )

    def _scan_completed(self, result: object) -> None:
        self._operation_busy = False
        self._networks = list(result) if isinstance(result, list) else []
        self._populate_networks()
        if self._networks:
            self._state = ApplicationState.NETWORKS_FOUND
            self._set_status(
                f"Scan complete. {len(self._networks)} network"
                f"{'s' if len(self._networks) != 1 else ''} detected."
            )
        else:
            self._state = ApplicationState.READY
            self._set_status(
                "Scan complete. No networks were detected; move closer or scan again."
            )
        self._apply_state()

    def _scan_failed(self, message: str) -> None:
        self._operation_busy = False
        self._state = ApplicationState.ERROR
        self.network_count.setText("Scan failed")
        self._set_status(message, error=True)
        self._apply_state()

    def _populate_networks(self) -> None:
        self.network_table.setRowCount(0)
        self.network_table.setRowCount(len(self._networks))
        for row, network in enumerate(self._networks):
            values = [
                network.display_ssid,
                str(network.channel) if network.channel else "—",
                f"{network.signal_bars}  {network.signal_strength}%",
                network.security,
            ]
            for column, text in enumerate(values):
                item = QTableWidgetItem(text)
                if column in {1, 2, 3}:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.network_table.setItem(row, column, item)
            self.network_table.setRowHeight(row, 40)
        count = len(self._networks)
        self.network_count.setText(f"{count} found")

    def _network_selected(self) -> None:
        rows = self.network_table.selectionModel().selectedRows()
        if not rows or self._state in {
            ApplicationState.SCANNING,
            ApplicationState.DEMONSTRATION_RUNNING,
        }:
            return
        row = rows[0].row()
        if row < 0 or row >= len(self._networks):
            return
        network = self._networks[row]
        self._selected_network = network
        self.selected_name.setText(network.display_ssid)
        self.bssid_value.setText(network.bssid)
        self.channel_value.setText(str(network.channel) if network.channel else "Unknown")
        self.security_value.setText(network.security)
        dbm = f" ({network.signal_dbm} dBm)" if network.signal_dbm is not None else ""
        self.signal_value.setText(f"{network.signal_label} · {network.signal_strength}%{dbm}")

        is_lab = self.config.lab_network.matches(network)
        self.authorized_badge.setVisible(is_lab)
        if not is_lab:
            self.selected_description.setText(
                "Nearby network — view only. Demonstration controls are unavailable."
            )
            self._device_status = DeviceStatus.UNKNOWN
            self.connection_value.setText("Not applicable")
            self._state = ApplicationState.NETWORKS_FOUND
            self._set_status(
                f"{network.display_ssid} selected. Choose the authorized lab network "
                "to run the demonstration."
            )
            self._apply_state()
            return

        self._state = ApplicationState.LAB_NETWORK_SELECTED
        explanation = self._controller.availability_explanation
        if explanation:
            self.selected_description.setText(
                "Authorized demonstration network. " + explanation
            )
            self._device_status = DeviceStatus.UNKNOWN
            self.connection_value.setText(DeviceStatus.UNKNOWN.value)
            self._set_status(explanation, error=True)
            self._apply_state()
            return

        self.selected_description.setText(
            "Authorized demonstration network. Verifying the access point and test device…"
        )
        self._device_status = DeviceStatus.CHECKING
        self.connection_value.setText(DeviceStatus.CHECKING.value)
        self._operation_busy = True
        self._set_status("Authenticating to the lab access point…")
        self._apply_state()
        expected_bssid = network.bssid
        self._status_check_bssid = expected_bssid
        self._start_task(
            lambda: self._controller.get_device_status(network),
            self._status_checked,
            self._status_check_failed,
        )

    def _status_checked(self, result: object) -> None:
        expected_bssid = self._status_check_bssid
        if not self._selection_is(expected_bssid):
            return
        self._operation_busy = False
        operation = self._as_operation_result(result)
        self._device_status = operation.device_status
        self.connection_value.setText(operation.device_status.value)
        self.selected_description.setText("Authorized demonstration network")
        self._set_status(operation.message)
        self._apply_state()

    def _status_check_failed(self, message: str) -> None:
        expected_bssid = self._status_check_bssid
        if not self._selection_is(expected_bssid):
            return
        self._operation_busy = False
        self._device_status = DeviceStatus.UNKNOWN
        self.connection_value.setText(DeviceStatus.UNKNOWN.value)
        self.selected_description.setText(
            "Authorized network selected, but access-point verification failed."
        )
        self._set_status(message, error=True)
        self._apply_state()

    def _disconnect(self) -> None:
        network = self._selected_network
        if (
            network is None
            or self._operation_busy
            or self._device_status is not DeviceStatus.CONNECTED
            or not self.config.lab_network.matches(network)
        ):
            return
        self._operation_busy = True
        self._state = ApplicationState.DEMONSTRATION_RUNNING
        self._device_status = DeviceStatus.CHECKING
        self.connection_value.setText("Disconnecting…")
        self.countdown_value.setText("Preparing…")
        self._set_status(
            f"Requesting a temporary administrative disconnect for "
            f"{self.config.lab_network.device_name}…"
        )
        self._apply_state()
        self._start_task(
            lambda: self._controller.disconnect(network),
            self._disconnect_completed,
            self._disconnect_failed,
        )

    def _disconnect_completed(self, result: object) -> None:
        self._operation_busy = False
        operation = self._as_operation_result(result)
        self._device_status = operation.device_status
        self.connection_value.setText(operation.device_status.value)
        self._demo_active = True
        self._state = ApplicationState.DEMONSTRATION_RUNNING
        self._deadline = time.monotonic() + self.config.demonstration_duration_seconds
        self._set_status(
            operation.message
            + f" Access will restore automatically in "
            f"{self.config.demonstration_duration_seconds} seconds."
        )
        self._update_countdown()
        if self._pending_close:
            self._begin_restore(automatic=True)
        else:
            self._countdown_timer.start()
        self._apply_state()

    def _disconnect_failed(self, message: str) -> None:
        self._operation_busy = False
        self._demo_active = False
        self._device_status = DeviceStatus.UNKNOWN
        self.connection_value.setText(DeviceStatus.UNKNOWN.value)
        self.countdown_value.setText("—")
        self._state = ApplicationState.LAB_NETWORK_SELECTED
        self._set_status(message, error=True)
        self._apply_state()

    def _update_countdown(self) -> None:
        if not self._demo_active or self._operation_busy:
            return
        remaining = max(0, math.ceil(self._deadline - time.monotonic()))
        minutes, seconds = divmod(remaining, 60)
        self.countdown_value.setText(f"{minutes:02d}:{seconds:02d}")
        if remaining <= 0:
            self._countdown_timer.stop()
            self._begin_restore(automatic=True)

    def _begin_restore(self, *, automatic: bool) -> None:
        network = self._selected_network
        if not self._demo_active or self._operation_busy or network is None:
            return
        self._countdown_timer.stop()
        self._operation_busy = True
        self._device_status = DeviceStatus.CHECKING
        self.connection_value.setText("Restoring…")
        self.countdown_value.setText("Restoring…")
        prefix = "Automatic restoration" if automatic else "Restoration"
        self._set_status(f"{prefix} in progress…")
        self._apply_state()
        self._start_task(
            lambda: self._controller.restore(network),
            self._restore_completed,
            self._restore_failed,
        )

    def _restore_completed(self, result: object) -> None:
        self._operation_busy = False
        self._demo_active = False
        operation = self._as_operation_result(result)
        self._device_status = operation.device_status
        self.connection_value.setText(operation.device_status.value)
        self.countdown_value.setText("—")
        self._state = ApplicationState.LAB_NETWORK_SELECTED
        self._set_status(operation.message + " Ready for another demonstration.")
        self._apply_state()

    def _restore_failed(self, message: str) -> None:
        self._operation_busy = False
        self._demo_active = True
        self._device_status = DeviceStatus.UNKNOWN
        self.connection_value.setText(DeviceStatus.UNKNOWN.value)
        self.countdown_value.setText("RESTORE NEEDED")
        self._state = ApplicationState.ERROR
        self._set_status(message, error=True)
        self._apply_state()
        if self._pending_close:
            self._pending_close = False
            QMessageBox.warning(
                self,
                "Restoration not confirmed",
                message
                + "\n\nWiFi Lab will remain open. Check the access point, then use "
                "Restore now before closing.",
                QMessageBox.StandardButton.Ok,
            )

    def _apply_state(self) -> None:
        adapter_ready = bool(self._adapter and self._adapter.can_scan)
        scanning = self._state is ApplicationState.SCANNING
        demonstrating = self._state is ApplicationState.DEMONSTRATION_RUNNING
        self.scan_progress.setVisible(scanning)
        self.scan_button.setEnabled(
            adapter_ready
            and not self._operation_busy
            and not self._demo_active
            and not demonstrating
        )
        self.network_table.setEnabled(
            bool(self._networks)
            and not self._operation_busy
            and not self._demo_active
            and not scanning
        )
        authorized_selection = bool(
            self._selected_network
            and self.config.lab_network.matches(self._selected_network)
        )
        self.disconnect_button.setEnabled(
            authorized_selection
            and self._controller.is_available
            and self._device_status is DeviceStatus.CONNECTED
            and not self._operation_busy
            and not self._demo_active
        )
        self.restore_button.setEnabled(self._demo_active and not self._operation_busy)

    def _clear_details(self) -> None:
        self.selected_name.setText("Select a network")
        self.selected_description.setText(
            "Choose any row to view access-point information."
        )
        self.authorized_badge.hide()
        for label in (
            self.bssid_value,
            self.channel_value,
            self.security_value,
            self.signal_value,
        ):
            label.setText("—")
        self._device_status = DeviceStatus.UNKNOWN
        self.connection_value.setText(DeviceStatus.UNKNOWN.value)
        self.countdown_value.setText("—")

    def _set_status(self, message: str, *, error: bool = False) -> None:
        self.status_message.setText(message)
        self.status_message.setProperty("error", error)
        self._refresh_style(self.status_message)

    @staticmethod
    def _refresh_style(widget: QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _selection_is(self, bssid: str) -> bool:
        return bool(self._selected_network and self._selected_network.bssid == bssid)

    @staticmethod
    def _as_operation_result(result: object) -> LabOperationResult:
        if not isinstance(result, LabOperationResult):
            raise RuntimeError("The lab controller returned an invalid result.")
        return result

    def _start_task(
        self,
        task: Callable[[], object],
        on_success: Callable[[object], None],
        on_failure: Callable[[str], None],
    ) -> None:
        thread = QThread(self)
        worker = TaskWorker(task, logger=self._logger)
        worker.moveToThread(thread)
        self._threads.add(thread)
        self._workers[thread] = worker
        thread.started.connect(worker.run)
        worker.succeeded.connect(on_success, Qt.ConnectionType.QueuedConnection)
        worker.failed.connect(on_failure, Qt.ConnectionType.QueuedConnection)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(
            self._thread_finished_from_signal, Qt.ConnectionType.QueuedConnection
        )
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _thread_finished_from_signal(self) -> None:
        thread = self.sender()
        if isinstance(thread, QThread):
            self._thread_finished(thread)

    def _thread_finished(self, thread: QThread) -> None:
        self._threads.discard(thread)
        self._workers.pop(thread, None)
        if not self._pending_close:
            return
        if self._demo_active:
            if not self._operation_busy:
                self._begin_restore(automatic=True)
            return
        if not self._threads:
            self._allow_close = True
            self.close()

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802 (Qt API)
        if self._allow_close:
            event.accept()
            return
        if self._demo_active or self._state is ApplicationState.DEMONSTRATION_RUNNING:
            event.ignore()
            self._pending_close = True
            self._set_status("Restoring the test device before WiFi Lab closes…")
            if self._demo_active and not self._operation_busy:
                self._begin_restore(automatic=True)
            return
        if self._threads:
            event.ignore()
            self._pending_close = True
            self._set_status("Finishing the current operation before closing…")
            return
        event.accept()
