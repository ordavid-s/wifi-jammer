"""Single-screen WiFi Lab interface using Tkinter and the standard library."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import logging
import math
from pathlib import Path
import time
import tkinter as tk
from tkinter import ttk
from typing import TypeVar

from core.adapter import AdapterManager
from core.configuration import AppConfig
from core.lab_controller import LabController, RestoreRequired
from core.models import AdapterInfo, DeviceStatus, LabOperationResult, WiFiNetwork
from core.scanner import NetworkScanner, ScannerError, ScanReport


T = TypeVar("T")


class MainWindow:
    def __init__(
        self, root: tk.Tk, config: AppConfig, *, assets: Path, logger: logging.Logger
    ) -> None:
        self.root = root
        self.config = config
        self._logger = logger
        self._adapter_manager = AdapterManager(
            config.preferred_monitor_interface,
            config.preferred_monitor_backend,
            logger=logger,
        )
        self._scanner = NetworkScanner(config.scan_timeout_seconds, logger=logger)
        self._controller = LabController(
            config.lab_network, config.controller, logger=logger
        )
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="wifi-lab")
        self._networks: dict[str, WiFiNetwork] = {}
        self._selected: WiFiNetwork | None = None
        self._demo_network: WiFiNetwork | None = None
        self._device_status = DeviceStatus.UNKNOWN
        self._busy = False
        self._closing = False
        self._countdown_job: str | None = None
        self._deadline = 0.0

        root.title(config.application_name)
        # Leave room for the window decorations and desktop panels. The
        # scrollable layout also fits screens shorter than the content.
        width = min(config.window_width, max(1, root.winfo_screenwidth() - 24))
        height = min(config.window_height, max(1, root.winfo_screenheight() - 72))
        root.geometry(f"{width}x{height}")
        root.minsize(min(width, 280), min(height, 180))
        self._padding = 8 if height < 540 else 16
        root.protocol("WM_DELETE_WINDOW", self._close)
        try:
            self._icon = tk.PhotoImage(file=str(assets / "icon.png"))
            root.iconphoto(True, self._icon)
        except tk.TclError:
            logger.debug("Could not load window icon", exc_info=True)

        self._configure_style()
        self._build()
        self._detect()

    def _configure_style(self) -> None:
        style = ttk.Style(self.root)
        if self.config.theme != "dark":
            return
        style.theme_use("clam")
        background = "#111827"
        panel = "#202938"
        text = "#e5e7eb"
        style.configure("TFrame", background=background)
        style.configure("TLabel", background=background, foreground=text)
        style.configure("TCheckbutton", background=background, foreground=text)
        style.map("TCheckbutton", background=[("active", background)])
        style.configure("TButton", background=panel, foreground=text, padding=(10, 6))
        style.map(
            "TButton",
            background=[("active", "#374151")],
            foreground=[("disabled", "#9ca3af")],
        )
        style.configure("Treeview", background=panel, fieldbackground=panel, foreground=text)
        style.configure("Treeview.Heading", background="#374151", foreground=text)
        style.map("Treeview", background=[("selected", "#1d4ed8")])

    def _build(self) -> None:
        outer = ttk.Frame(self.root)
        outer.pack(fill="both", expand=True)
        color = (
            ttk.Style(self.root).lookup("TFrame", "background")
            or self.root.cget("background")
        )
        self._viewport = tk.Canvas(outer, background=color, highlightthickness=0)
        page_scroll = ttk.Scrollbar(outer, orient="vertical", command=self._viewport.yview)
        page_scroll.pack(side="right", fill="y")
        self._viewport.configure(yscrollcommand=page_scroll.set)
        self._viewport.pack(side="left", fill="both", expand=True)
        frame = ttk.Frame(self._viewport, padding=self._padding)
        self._page = self._viewport.create_window((0, 0), window=frame, anchor="nw")
        frame.bind("<Configure>", self._update_scroll_region)
        ttk.Label(
            frame, text=self.config.application_name,
            font=("TkDefaultFont", 16 if self._padding == 8 else 20, "bold"),
        ).pack(anchor="w")

        self._adapter_label = ttk.Label(frame, text="Checking wireless adapters…")
        self._adapter_label.pack(fill="x", pady=(4, 0))
        adapter_bar = ttk.Frame(frame)
        adapter_bar.pack(fill="x", pady=(4, 6))
        self._scan_button = ttk.Button(
            adapter_bar, text="Scan Wi-Fi", command=self._scan
        )
        self._scan_button.pack(side="left")
        self._monitor_only = tk.BooleanVar(master=self.root, value=False)
        self._monitor_check = ttk.Checkbutton(
            adapter_bar, text="Monitor only", variable=self._monitor_only
        )
        self._monitor_check.pack(side="right")

        table = ttk.Frame(frame)
        table.pack(fill="both", expand=True)
        columns = ("network", "channel", "signal", "security")
        self._table = ttk.Treeview(
            table, columns=columns, show="headings", selectmode="browse", height=3
        )
        for name, title, width in (
            ("network", "Network", 210),
            ("channel", "Ch.", 60),
            ("signal", "Signal", 70),
            ("security", "Security", 100),
        ):
            self._table.heading(name, text=title)
            is_name = name == "network"
            self._table.column(
                name, width=width, minwidth=1, stretch=is_name,
                anchor="w" if is_name else "center"
            )
        self._table_scroll = ttk.Scrollbar(table, orient="vertical", command=self._table.yview)
        self._table.configure(yscrollcommand=self._table_scroll.set)
        self._table_scroll.pack(side="right", fill="y")
        self._table.pack(side="left", fill="both", expand=True)
        self._table.bind("<<TreeviewSelect>>", self._select_network)

        self._selected_label = ttk.Label(
            frame, text="Select a network to see its details.", wraplength=445
        )
        self._selected_label.pack(fill="x", pady=(6, 3))
        self._device_label = ttk.Label(
            frame, text="Select the lab network to check its test device."
        )
        self._device_label.pack(fill="x")
        demo_bar = ttk.Frame(frame)
        demo_bar.pack(fill="x", pady=(3, 6))
        self._restore_button = ttk.Button(demo_bar, text="Restore", command=self._restore)
        self._restore_button.pack(side="right")
        self._disconnect_button = ttk.Button(
            demo_bar, text="Disconnect", command=self._disconnect
        )
        self._disconnect_button.pack(side="right", padx=(8, 6))
        self._progress = ttk.Progressbar(frame, mode="indeterminate", length=120)
        self._progress.pack(fill="x")
        self._status_label = ttk.Label(frame, text="", wraplength=450)
        self._status_label.pack(fill="x", pady=(6, 0))
        self._viewport.bind("<Configure>", self._fit_page)
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.root.bind(event, self._scroll_page, add="+")

    def _update_scroll_region(self, _event: tk.Event) -> None:
        bounds = self._viewport.bbox(self._page)
        if bounds is not None:
            self._viewport.configure(scrollregion=bounds)

    def _fit_page(self, event: tk.Event) -> None:
        self._viewport.itemconfigure(self._page, width=event.width)
        content_width = max(1, event.width - 2 * self._padding)
        for label in (
            self._adapter_label, self._selected_label, self._device_label, self._status_label
        ):
            label.configure(wraplength=content_width)

        table_width = max(1, content_width - self._table_scroll.winfo_reqwidth() - 4)
        channel = min(58, max(32, table_width // 8))
        signal = min(68, max(42, table_width // 7))
        security = min(122, max(58, table_width // 4))
        self._table.column("network", width=max(1, table_width - channel - signal - security))
        self._table.column("channel", width=channel)
        self._table.column("signal", width=signal)
        self._table.column("security", width=security)
        self._table.configure(height=max(3, min(20, (event.height - 225) // 22)))

    def _scroll_page(self, event: tk.Event) -> str | None:
        if event.widget is self._table or self._viewport.yview() == (0.0, 1.0):
            return None
        upward = event.num == 4 or (event.num != 5 and event.delta > 0)
        self._viewport.yview_scroll(-1 if upward else 1, "units")
        return "break"

    def _status(self, message: str) -> None:
        self._status_label.configure(text=message)

    def _render_controls(self) -> None:
        idle = not self._busy and not self._closing
        can_interact = idle and self._demo_network is None
        self._scan_button.configure(state="normal" if can_interact else "disabled")
        self._monitor_check.configure(state="normal" if can_interact else "disabled")
        self._table.configure(
            selectmode="browse" if can_interact else "none"
        )
        disconnect_available = (
            idle
            and self._demo_network is None
            and self._selected is not None
            and self.config.lab_network.matches(self._selected)
            and self._device_status is DeviceStatus.CONNECTED
        )
        self._disconnect_button.configure(
            state="normal" if disconnect_available else "disabled"
        )
        self._restore_button.configure(
            state="normal" if idle and self._demo_network is not None else "disabled"
        )
        if self._busy:
            self._progress.start(14)
        else:
            self._progress.stop()

    def _run(
        self,
        task: Callable[[], T],
        done: Callable[[T], None],
        failed: Callable[[Exception], None] | None = None,
    ) -> None:
        self._busy = True
        self._render_controls()
        future = self._executor.submit(task)

        def check() -> None:
            if not future.done():
                self.root.after(80, check)
                return
            self._busy = False
            try:
                result = future.result()
            except Exception as exc:
                self._logger.exception("WiFi Lab operation failed")
                if failed is None:
                    self._status(str(exc))
                else:
                    failed(exc)
            else:
                done(result)
            self._render_controls()
            if self._closing:
                self._finish_close()

        self.root.after(80, check)

    def _detect(self) -> None:
        self._status("Checking wireless adapters…")

        def done(adapter: AdapterInfo) -> None:
            self._show_adapter(adapter)
            self._status(adapter.explanation)

        self._run(self._adapter_manager.detect, done)

    def _show_adapter(self, adapter: AdapterInfo, backend: str = "") -> None:
        if not adapter.can_scan:
            self._adapter_label.configure(text=adapter.status_title)
            return
        backend = backend or adapter.scan_backend
        scan_kind = {
            "airodump-ng": "Monitor · channel hopping",
            "tshark": "Monitor · current channel",
            "nmcli": "Managed · NetworkManager",
            "iw": "Managed · passive scan",
        }[backend]
        self._adapter_label.configure(text=f"{adapter.name} · {scan_kind}")

    def _scan(self) -> None:
        if self._busy or self._closing or self._demo_network is not None:
            return

        self._networks.clear()
        self._table.delete(*self._table.get_children())
        self._clear_selection()
        monitor_only = self._monitor_only.get()
        self._status("Checking adapters and scanning…")

        def discover() -> tuple[AdapterInfo, ScanReport | None, str]:
            adapter = self._adapter_manager.detect(monitor_only=monitor_only)
            if not adapter.can_scan:
                return adapter, None, adapter.explanation
            try:
                return adapter, self._scanner.scan_with_fallback(adapter), ""
            except ScannerError as exc:
                return adapter, None, str(exc)

        def done(result: tuple[AdapterInfo, ScanReport | None, str]) -> None:
            adapter, report, error = result
            self._show_adapter(adapter, report.backend if report else "")
            if report is None:
                self._status(error)
                return
            for network in report.networks:
                self._networks[network.bssid] = network
                self._table.insert(
                    "", "end", iid=network.bssid, values=(
                        network.display_ssid, network.channel or "—",
                        f"{network.signal_strength}%", network.security,
                    ),
                )
            count = len(report.networks)
            message = f"Scan complete · {count} {'network' if count == 1 else 'networks'} found."
            if report.fallback_from:
                message += f" Used {report.backend} because {report.fallback_from} could not scan."
            if not count and report.backend == "tshark":
                message += " No beacons received on the current channel."
            self._status(message)

        self._run(discover, done)

    def _select_network(self, _event: tk.Event) -> None:
        if self._busy or self._closing or self._demo_network is not None:
            return
        selection = self._table.selection()
        network = self._networks.get(selection[0]) if selection else None
        if network is None:
            self._clear_selection()
            self._render_controls()
            return
        if network is self._selected:
            return
        self._selected = network
        self._device_status = DeviceStatus.UNKNOWN
        is_lab = self.config.lab_network.matches(network)
        network_kind = "Configured lab network" if is_lab else "View only"
        self._selected_label.configure(
            text=f"{network.display_ssid} · {network.bssid} · {network_kind}\n"
                 f"Signal: {network.signal_label}"
        )
        if not is_lab:
            self._device_label.configure(text="Controls are available for the configured lab network.")
            self._status("Network selected.")
            self._render_controls()
            return
        explanation = self._controller.availability_explanation
        if explanation:
            self._device_label.configure(text="Demonstration controls unavailable")
            self._status(explanation)
            self._render_controls()
            return

        self._show_device("Checking connection…")
        self._status("Verifying the lab access point…")

        def done(result: LabOperationResult) -> None:
            self._device_status = result.device_status
            self._show_device(result.device_status.value)
            self._status(result.message)

        def failed(error: Exception) -> None:
            self._show_device(DeviceStatus.UNKNOWN.value)
            self._status(str(error))

        self._run(lambda: self._controller.get_device_status(network), done, failed)

    def _clear_selection(self) -> None:
        self._selected = None
        self._device_status = DeviceStatus.UNKNOWN
        self._selected_label.configure(text="Select a network to see its details.")
        self._device_label.configure(text="Select the lab network to check its test device.")

    def _show_device(self, status: str) -> None:
        self._device_label.configure(text=f"{self.config.lab_network.device_name} · {status}")

    def _disconnect(self) -> None:
        network = self._selected
        if (
            self._busy
            or self._closing
            or self._demo_network is not None
            or network is None
            or self._device_status is not DeviceStatus.CONNECTED
            or not self.config.lab_network.matches(network)
        ):
            return
        self._device_status = DeviceStatus.UNKNOWN
        self._show_device("Disconnecting…")
        self._status("Running the configured lab demonstration…")

        def done(result: LabOperationResult) -> None:
            self._demo_network = network
            self._device_status = result.device_status
            self._status(result.message)
            self._deadline = time.monotonic() + self.config.demonstration_duration_seconds
            self._count_down()

        def failed(error: Exception) -> None:
            if isinstance(error, RestoreRequired):
                self._demo_network = network
                self._show_device("Restore required")
            else:
                self._show_device(DeviceStatus.UNKNOWN.value)
            self._status(str(error))

        self._run(lambda: self._controller.disconnect(network), done, failed)

    def _count_down(self) -> None:
        self._countdown_job = None
        remaining = math.ceil(self._deadline - time.monotonic())
        if remaining <= 0:
            self._restore()
            return
        self._show_device(f"Disconnected · restore in {remaining}s")
        self._countdown_job = self.root.after(200, self._count_down)

    def _restore(self) -> None:
        network = self._demo_network
        if network is None or self._busy:
            return
        if self._countdown_job is not None:
            self.root.after_cancel(self._countdown_job)
            self._countdown_job = None
        self._show_device("Restoring…")
        self._status("Restoring the test device…")

        def done(result: LabOperationResult) -> None:
            self._demo_network = None
            self._device_status = result.device_status
            self._show_device(result.device_status.value)
            self._status(result.message)

        def failed(error: Exception) -> None:
            self._closing = False
            self._show_device("Restore required")
            self._status(f"{error} Retry Restore after checking the lab access point.")

        self._run(lambda: self._controller.restore(network), done, failed)

    def _close(self) -> None:
        self._closing = True
        self._render_controls()
        self._finish_close()

    def _finish_close(self) -> None:
        if self._busy:
            self._status("Finishing the current operation before closing…")
        elif self._demo_network is not None:
            self._restore()
        else:
            self._executor.shutdown(wait=False)
            self.root.destroy()
