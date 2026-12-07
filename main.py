
import json
import os
import sys
import time
import traceback
import urllib.parse
import urllib.request
import subprocess
from pathlib import Path

import minecraft_launcher_lib as mcl

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout,
    QHBoxLayout, QLabel, QPushButton, QComboBox,
    QLineEdit, QProgressBar, QTabWidget, QListWidget,
    QMessageBox, QFrame, QGridLayout
)

APP_NAME = "CariLauncher"
BASE_DIR = Path.home() / ".cari-launcher"
MC_DIR = BASE_DIR / "game"
CONFIG = BASE_DIR / "settings.json"


# =========================
# CONFIGURATION
# =========================

def load_config():
    default = {
        "username": "Player",
        "memory": "4096",
        "keybind": "0"
    }

    try:
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
        default.update(data)
    except Exception:
        pass

    return default


def save_config(data):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(
        json.dumps(data, indent=4, ensure_ascii=False),
        encoding="utf-8"
    )


def instance_dir(version, loader):
    safe = "".join(
        c for c in f"{version}-{loader.lower()}"
        if c.isalnum() or c in "-._"
    )

    return MC_DIR / "instances" / safe


# =========================
# BACKGROUND TASK
# =========================

class Task(QThread):
    progress = Signal(int, str)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, action, *args):
        super().__init__()
        self.action = action
        self.args = args

    def callback(self):
        state = {
            "max": 0,
            "progress": 0,
            "status": "Загрузка..."
        }

        def update():
            total = state["max"]
            current = state["progress"]

            percent = (
                int(current * 100 / total)
                if total > 0 else 0
            )

            self.progress.emit(
                max(0, min(100, percent)),
                state["status"]
            )

        def set_status(value):
            state["status"] = str(value)
            update()

        def set_progress(value):
            state["progress"] = int(value)
            update()

        def set_max(value):
            state["max"] = int(value)
            update()

        return {
            "setStatus": set_status,
            "setProgress": set_progress,
            "setMax": set_max
        }

    def run(self):
        try:
            result = self.action(
                *self.args,
                self.callback(),
                self.progress
            )

            self.done.emit(str(result or "Готово"))

        except Exception as error:
            self.failed.emit(
                f"{error}\n\n{traceback.format_exc()}"
            )


# =========================
# MINECRAFT VERSIONS
# =========================

def get_release_versions():
    versions = mcl.utils.get_version_list()

    return [
        item["id"]
        for item in versions
        if item.get("type") == "release"
    ]


# =========================
# INSTALL GAME
# =========================

def install_game(version, loader, callback, progress_signal):
    game_dir = instance_dir(version, loader)
    game_dir.mkdir(parents=True, exist_ok=True)

    progress_signal.emit(5, "Подготовка установки...")

    if loader == "Vanilla":

        mcl.install.install_minecraft_version(
            version,
            str(game_dir),
            callback=callback
        )

    elif loader == "Fabric":

        mcl.fabric.install_fabric(
            version,
            str(game_dir),
            callback=callback
        )

    elif loader == "Forge":

        forge_version = mcl.forge.find_forge_version(version)

        if not forge_version:
            raise RuntimeError(
                f"Forge для Minecraft {version} не найден."
            )

        mcl.forge.install_forge_version(
            forge_version,
            str(game_dir),
            callback=callback
        )

    else:
        raise RuntimeError("Неизвестный загрузчик.")

    return (
        f"Установка {version} ({loader}) завершена!"
    )


# =========================
# FIND INSTALLED VERSION
# =========================

def find_game_id(version, loader, game_dir):
    installed = mcl.utils.get_installed_versions(
        str(game_dir)
    )

    ids = [
        item.get("id", "")
        for item in installed
    ]

    if loader == "Vanilla":
        return version if version in ids else None

    if loader == "Fabric":

        matches = [
            item for item in ids
            if item.startswith("fabric-loader-")
            and item.endswith("-" + version)
        ]

    elif loader == "Forge":

        matches = [
            item for item in ids
            if "forge" in item.lower()
            and version in item
        ]

    else:
        matches = []

    return matches[0] if matches else None


# =========================
# LAUNCH GAME
# =========================

def launch_game(version, loader, username, memory):
    game_dir = instance_dir(version, loader)

    if not game_dir.exists():
        raise RuntimeError("Папка игры не найдена.")

    game_id = find_game_id(
        version,
        loader,
        game_dir
    )

    if not game_id:
        raise RuntimeError(
            "Версия не установлена. "
            "Сначала нажми «Установить версию»."
        )

    try:
        memory_value = int(memory)
    except ValueError:
        memory_value = 4096

    memory_value = max(
        1024,
        min(memory_value, 16384)
    )

    options = {
        "username": username or "Player",
        "uuid": "00000000-0000-0000-0000-000000000000",
        "token": "",
        "jvmArguments": [
            f"-Xmx{memory_value}M",
            "-Xms512M"
        ],
        "launcherName": APP_NAME,
        "launcherVersion": "1.0.0"
    }

    command = mcl.command.get_minecraft_command(
        game_id,
        str(game_dir),
        options
    )

    subprocess.Popen(
        command,
        cwd=str(game_dir)
    )


# =========================
# MODRINTH MOD INSTALLATION
# =========================

def install_modrinth_project(
    project,
    mc_version,
    loader,
    target_dir,
    progress_signal
):
    query = urllib.parse.urlencode({
        "game_versions": json.dumps([mc_version]),
        "loaders": json.dumps([loader.lower()])
    })

    url = (
        f"https://api.modrinth.com/v2/project/"
        f"{project}/version?{query}"
    )

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "CariLauncher/1.0"
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=30
    ) as response:

        versions = json.loads(
            response.read().decode("utf-8")
        )

    if not versions:
        raise RuntimeError(
            f"Нет совместимой версии для {project}."
        )

    files = versions[0].get("files", [])

    if not files:
        raise RuntimeError("Файл мода не найден.")

    file_info = next(
        (
            item for item in files
            if item.get("primary")
        ),
        files[0]
    )

    target_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    destination = target_dir / file_info["filename"]

    if destination.exists() and destination.stat().st_size > 0:
        progress_signal.emit(
            100,
            f"Уже установлен: {file_info['filename']}"
        )
        return

    request = urllib.request.Request(
        file_info["url"],
        headers={
            "User-Agent": "CariLauncher/1.0"
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=60
    ) as response:

        total = int(
            response.headers.get("Content-Length", 0) or 0
        )

        downloaded = 0
        started = time.time()

        with open(destination, "wb") as output:

            while True:
                chunk = response.read(128 * 1024)

                if not chunk:
                    break

                output.write(chunk)
                downloaded += len(chunk)

                percent = (
                    int(downloaded * 100 / total)
                    if total else 0
                )

                elapsed = max(
                    0.1,
                    time.time() - started
                )

                speed = downloaded / elapsed

                eta = (
                    int((total - downloaded) / speed)
                    if total and speed else 0
                )

                progress_signal.emit(
                    percent,
                    f"{file_info['filename']} • "
                    f"{percent}% • осталось ~{eta} сек."
                )

    if (
        not destination.exists()
        or destination.stat().st_size == 0
    ):
        raise RuntimeError(
            "Скачанный файл пустой."
        )

    progress_signal.emit(
        100,
        f"Установлен {file_info['filename']}"
    )


# =========================
# MAIN WINDOW
# =========================

class MainWindow(QMainWindow):

    def __init__(self):
        super().__init__()

        self.cfg = load_config()
        self.task = None

        self.setWindowTitle(APP_NAME)
        self.resize(1040, 700)
        self.setMinimumSize(900, 620)

        self.setStyleSheet("""
        QMainWindow, QWidget {
            background:#0b0d12;
            color:#e9edf5;
            font-family:'Segoe UI';
            font-size:14px;
        }

        QFrame#panel {
            background:#141923;
            border:1px solid #252d3b;
            border-radius:14px;
        }

        QLabel#muted {
            color:#8d98aa;
        }

        QPushButton {
            background:#202938;
            color:#f4f6fb;
            border:1px solid #303b4e;
            border-radius:9px;
            padding:11px 16px;
        }

        QPushButton:hover {
            background:#2b384b;
            border-color:#e34b58;
        }

        QPushButton#primary {
            background:#c92e42;
            border:0;
            font-weight:700;
        }

        QPushButton#primary:hover {
            background:#e13b50;
        }

        QComboBox, QLineEdit {
            background:#0e131c;
            border:1px solid #303b4e;
            border-radius:8px;
            padding:10px;
            color:#fff;
        }

        QTabWidget::pane {
            border:1px solid #252d3b;
            border-radius:12px;
        }

        QTabBar::tab {
            background:#111722;
            padding:12px 20px;
            margin-right:4px;
            border-radius:8px;
            color:#aab4c4;
        }

        QTabBar::tab:selected {
            background:#c92e42;
            color:white;
        }

        QListWidget {
            background:#0e131c;
            border:1px solid #303b4e;
            border-radius:8px;
            padding:6px;
        }

        QProgressBar {
            background:#0e131c;
            border:1px solid #303b4e;
            border-radius:7px;
            text-align:center;
            height:18px;
        }

        QProgressBar::chunk {
            background:#d83b50;
            border-radius:6px;
        }
        """)

        root = QWidget()
        self.setCentralWidget(root)

        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)

        header = QHBoxLayout()
        brand = QVBoxLayout()

        title = QLabel(
            "CARI<span style='color:#e5485b'>LAUNCHER</span>"
        )

        title.setTextFormat(Qt.RichText)
        title.setStyleSheet(
            "font-size:28px;font-weight:900;letter-spacing:2px"
        )

        subtitle = QLabel(
            "Minecraft Java • версии, моды и оптимизация"
        )

        subtitle.setObjectName("muted")

        brand.addWidget(title)
        brand.addWidget(subtitle)

        header.addLayout(brand)
        header.addStretch()

        self.status = QLabel("ГОТОВ К РАБОТЕ")

        self.status.setStyleSheet(
            "color:#8ee0ad;font-weight:700"
        )

        header.addWidget(self.status)
        layout.addLayout(header)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        self.build_play_tab()
        self.build_mods_tab()
        self.build_settings_tab()

        self.progress = QProgressBar()
        self.progress.setValue(0)

        layout.addWidget(self.progress)

        self.progress_text = QLabel(
            "Ожидание действий"
        )

        self.progress_text.setObjectName("muted")
        layout.addWidget(self.progress_text)

        self.refresh_versions()

    # =========================

    def panel(self, layout):
        frame = QFrame()
        frame.setObjectName("panel")
        frame.setLayout(layout)
        return frame

    # =========================
    # PLAY TAB
    # =========================

    def build_play_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setSpacing(14)

        intro = QVBoxLayout()

        intro.addWidget(
            QLabel("Запуск игры")
        )

        intro.addWidget(
            QLabel(
                "Выбери релиз Minecraft и загрузчик. "
                "Снапшоты не показываются."
            )
        )

        layout.addWidget(
            self.panel(intro)
        )

        grid = QGridLayout()
        grid.setSpacing(12)

        self.version = QComboBox()
        self.version.setEditable(True)
        self.version.setInsertPolicy(
            QComboBox.NoInsert
        )

        self.loader = QComboBox()
        self.loader.addItems([
            "Fabric",
            "Forge",
            "Vanilla"
        ])

        self.username = QLineEdit(
            self.cfg.get("username", "Player")
        )

        self.username.setPlaceholderText(
            "Имя игрока"
        )

        self.memory = QComboBox()

        self.memory.addItems([
            "2048",
            "3072",
            "4096",
            "6144",
            "8192"
        ])

        self.memory.setCurrentText(
            self.cfg.get("memory", "4096")
        )

        grid.addWidget(
            QLabel("Версия Minecraft"), 0, 0
        )

        grid.addWidget(
            QLabel("Загрузчик"), 0, 1
        )

        grid.addWidget(
            self.version, 1, 0
        )

        grid.addWidget(
            self.loader, 1, 1
        )

        grid.addWidget(
            QLabel("Имя игрока"), 2, 0
        )

        grid.addWidget(
            QLabel("Память (МБ)"), 2, 1
        )

        grid.addWidget(
            self.username, 3, 0
        )

        grid.addWidget(
            self.memory, 3, 1
        )

        layout.addWidget(
            self.panel(grid)
        )

        buttons = QHBoxLayout()

        install = QPushButton(
            "УСТАНОВИТЬ ВЕРСИЮ"
        )

        install.setObjectName("primary")
        install.clicked.connect(
            self.install_selected
        )

        play = QPushButton(
            "ЗАПУСТИТЬ ИГРУ"
        )

        play.clicked.connect(
            self.play_selected
        )

        refresh = QPushButton(
            "ОБНОВИТЬ СПИСОК"
        )

        refresh.clicked.connect(
            self.refresh_versions
        )

        buttons.addWidget(install)
        buttons.addWidget(play)
        buttons.addWidget(refresh)

        layout.addLayout(buttons)

        directories = QGridLayout()

        folders = [
            ("Папка игры", ""),
            ("Моды", "mods"),
            ("Ресурспаки", "resourcepacks"),
            ("Скриншоты", "screenshots")
        ]

        for index, (label, folder) in enumerate(folders):

            button = QPushButton(
                "ОТКРЫТЬ: " + label
            )

            button.clicked.connect(
                lambda checked=False, f=folder:
                self.open_folder(f)
            )

            directories.addWidget(
                button,
                index // 2,
                index % 2
            )

        layout.addWidget(
            self.panel(directories)
        )

        layout.addStretch()

        self.tabs.addTab(
            tab,
            "Главная"
        )

    # =========================
    # MODS TAB
    # =========================

    def build_mods_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        layout.addWidget(
            QLabel("Оптимизация и моды")
        )

        note = QLabel(
            "Моды скачиваются только при наличии "
            "совместимой версии."
        )

        note.setObjectName("muted")
        layout.addWidget(note)

        self.mods_list = QListWidget()

        self.mods_list.addItems([
            "Sodium — оптимизация рендеринга",
            "Lithium — оптимизация логики",
            "FerriteCore — экономия памяти",
            "ImmediatelyFast — ускорение отрисовки"
        ])

        layout.addWidget(
            self.mods_list
        )

        button = QPushButton(
            "УСТАНОВИТЬ РЕКОМЕНДОВАННУЮ ОПТИМИЗАЦИЮ"
        )

        button.setObjectName("primary")
        button.clicked.connect(
            self.install_optimization
        )

        layout.addWidget(button)

        info = QLabel(
            "Fabric: Sodium, Lithium, FerriteCore, "
            "ImmediatelyFast.\n"
            "Forge: Embeddium, FerriteCore."
        )

        info.setWordWrap(True)
        info.setObjectName("muted")

        layout.addWidget(info)

        self.tabs.addTab(
            tab,
            "Моды / FPS"
        )

    # =========================
    # SETTINGS TAB
    # =========================

    def build_settings_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        layout.addWidget(
            QLabel("Настройки CariLauncher")
        )

        self.keybind = QLineEdit(
            self.cfg.get("keybind", "0")
        )

        self.keybind.setPlaceholderText(
            "Например: 0"
        )

        layout.addWidget(
            QLabel(
                "Клавиша открытия игрового меню CariHelper"
            )
        )

        layout.addWidget(
            self.keybind
        )

        save = QPushButton(
            "СОХРАНИТЬ НАСТРОЙКИ"
        )

        save.setObjectName("primary")
        save.clicked.connect(
            self.save_settings
        )

        layout.addWidget(save)

        note = QLabel(
            "Сейчас используется офлайн-профиль. "
            "Для серверов с лицензией потребуется Microsoft OAuth."
        )

        note.setWordWrap(True)
        note.setObjectName("muted")

        layout.addWidget(note)
        layout.addStretch()

        self.tabs.addTab(
            tab,
            "Настройки"
        )

    # =========================
    # REFRESH VERSIONS
    # =========================

    def refresh_versions(self):
        if self.task and self.task.isRunning():
            return

        try:
            self.status.setText(
                "ЗАГРУЗКА СПИСКА..."
            )

            versions = get_release_versions()

            self.version.clear()
            self.version.addItems(versions)

            if "1.21.11" in versions:
                self.version.setCurrentText(
                    "1.21.11"
                )

            elif versions:
                self.version.setCurrentIndex(0)

            self.status.setText(
                f"НАЙДЕНО РЕЛИЗОВ: {len(versions)}"
            )

        except Exception as error:
            QMessageBox.warning(
                self,
                "Ошибка",
                str(error)
            )

            self.status.setText(
                "ОШИБКА СПИСКА"
            )

    # =========================
    # START TASK
    # =========================

    def start_task(self, action, *args):
        if self.task and self.task.isRunning():
            QMessageBox.information(
                self,
                "Операция выполняется",
                "Дождись завершения текущей операции."
            )
            return

        self.progress.setValue(0)

        self.progress_text.setText(
            "Подготовка..."
        )

        self.status.setText(
            "ВЫПОЛНЯЕТСЯ"
        )

        self.task = Task(
            action,
            *args
        )

        self.task.progress.connect(
            self.on_progress
        )

        self.task.done.connect(
            self.on_done
        )

        self.task.failed.connect(
            self.on_failed
        )

        self.task.start()

    # =========================
    # INSTALL SELECTED
    # =========================

    def install_selected(self):
        version = self.version.currentText().strip()
        loader = self.loader.currentText()

        if not version:
            QMessageBox.warning(
                self,
                "Версия",
                "Выбери версию Minecraft."
            )
            return

        self.start_task(
            install_game,
            version,
            loader
        )

    # =========================
    # PLAY SELECTED
    # =========================

    def play_selected(self):
        try:
            launch_game(
                self.version.currentText().strip(),
                self.loader.currentText(),
                self.username.text().strip(),
                self.memory.currentText()
            )

            self.status.setText(
                "ИГРА ЗАПУЩЕНА"
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "Не удалось запустить",
                str(error)
            )

    # =========================
    # INSTALL OPTIMIZATION
    # =========================

    def install_optimization(self):
        version = self.version.currentText().strip()
        loader = self.loader.currentText()

        if loader == "Vanilla":
            QMessageBox.information(
                self,
                "Выбери загрузчик",
                "Для модов выбери Fabric или Forge."
            )
            return

        if not version:
            QMessageBox.warning(
                self,
                "Версия",
                "Выбери версию Minecraft."
            )
            return

        def worker(callback, progress_signal):
            target = (
                instance_dir(version, loader) / "mods"
            )

            if loader == "Fabric":
                projects = [
                    "sodium",
                    "lithium",
                    "ferrite-core",
                    "immediatelyfast"
                ]

            else:
                projects = [
                    "embeddium",
                    "ferrite-core"
                ]

            errors = []

            for project in projects:
                try:
                    progress_signal.emit(
                        0,
                        f"Загрузка {project}..."
                    )

                    install_modrinth_project(
                        project,
                        version,
                        loader,
                        target,
                        progress_signal
                    )

                except Exception as error:
                    errors.append(
                        f"{project}: {error}"
                    )

            if len(errors) == len(projects):
                raise RuntimeError(
                    "Не удалось установить ни одного мода:\n"
                    + "\n".join(errors)
                )

            if errors:
                return (
                    "Оптимизация установлена частично.\n"
                    + "\n".join(errors)
                )

            return (
                "Вся оптимизация успешно установлена!"
            )

        self.start_task(worker)

    # =========================
    # OPEN FOLDER
    # =========================

    def open_folder(self, subfolder):
        path = instance_dir(
            self.version.currentText().strip() or "default",
            self.loader.currentText()
        )

        if subfolder:
            path = path / subfolder

        path.mkdir(
            parents=True,
            exist_ok=True
        )

        try:
            if sys.platform == "win32":
                os.startfile(str(path))

            elif sys.platform == "darwin":
                subprocess.Popen([
                    "open",
                    str(path)
                ])

            else:
                subprocess.Popen([
                    "xdg-open",
                    str(path)
                ])

        except Exception as error:
            QMessageBox.warning(
                self,
                "Не удалось открыть папку",
                str(error)
            )

    # =========================
    # SAVE SETTINGS
    # =========================

    def save_settings(self):
        self.cfg.update({
            "username": (
                self.username.text().strip()
                or "Player"
            ),

            "memory": self.memory.currentText(),

            "keybind": (
                self.keybind.text().strip()
                or "0"
            )
        })

        try:
            save_config(self.cfg)

            QMessageBox.information(
                self,
                "Сохранено",
                "Настройки CariLauncher сохранены."
            )

        except Exception as error:
            QMessageBox.critical(
                self,
                "Ошибка сохранения",
                str(error)
            )

    # =========================
    # PROGRESS
    # =========================

    def on_progress(self, percent, message):
        self.progress.setValue(percent)
        self.progress_text.setText(message)

    def on_done(self, message):
        self.progress.setValue(100)
        self.progress_text.setText(message)
        self.status.setText("ГОТОВО")

        QMessageBox.information(
            self,
            "CariLauncher",
            message
        )

    def on_failed(self, message):
        self.status.setText("ОШИБКА")

        self.progress_text.setText(
            "Операция завершилась с ошибкой."
        )

        QMessageBox.critical(
            self,
            "Ошибка операции",
            message
        )


# =========================
# APPLICATION
# =========================

if __name__ == "__main__":
    app = QApplication(sys.argv)

    app.setFont(
        QFont("Segoe UI", 10)
    )

    window = MainWindow()
    window.show()

    sys.exit(app.exec())
