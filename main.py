import gc
import json
import logging
import os
import re
import subprocess
import sys
import time
import traceback
import urllib.parse
import urllib.request
from pathlib import Path

try:
    import minecraft_launcher_lib as mcl
except ImportError:
    mcl = None

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QComboBox, QLineEdit, QProgressBar,
    QListWidget, QMessageBox, QFrame, QGridLayout, QStackedWidget,
    QSpinBox, QCheckBox, QAbstractItemView
)

APP_NAME = "CariLauncher"
APP_VERSION = "1.1.0"
APP_DIR = Path.home() / ".cari-launcher"
MC_DIR = APP_DIR / "game"
CONFIG = APP_DIR / "settings.json"
VERSION_CACHE = APP_DIR / "release_versions.json"
LOG_DIR = APP_DIR / "logs"
LOG_FILE = LOG_DIR / "launcher.log"
CACHE_SECONDS = 6 * 60 * 60


def setup_logging():
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2 * 1024 * 1024:
            backup = LOG_DIR / "launcher.old.log"
            if backup.exists():
                backup.unlink()
            LOG_FILE.replace(backup)
    except OSError:
        pass
    logging.basicConfig(
        filename=str(LOG_FILE), level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        encoding="utf-8"
    )


def default_config():
    return {
        "nicknames": [],
        "selected_nickname": "",
        "memory": "4096",
        "keybind": "0",
        "version_cache": True,
    }


def load_config():
    cfg = default_config()
    try:
        loaded = json.loads(CONFIG.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            cfg.update(loaded)
    except (OSError, ValueError, TypeError):
        logging.info("No readable settings file; using defaults.")
    # Migrate old single username, but never invent a default nickname.
    old_name = str(cfg.pop("username", "") or "").strip()
    names = cfg.get("nicknames", [])
    if not isinstance(names, list):
        names = []
    names = [str(n).strip() for n in names if str(n).strip()]
    if old_name and old_name.lower() != "player" and old_name not in names:
        names.insert(0, old_name)
    cfg["nicknames"] = list(dict.fromkeys(names))
    selected = str(cfg.get("selected_nickname", "") or "").strip()
    if selected not in cfg["nicknames"]:
        cfg["selected_nickname"] = names[0] if names else ""
    return cfg


def save_config(data):
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONFIG)


class Task(QThread):
    progress = Signal(int, str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, action, *args):
        super().__init__()
        self.action = action
        self.args = args

    def callback(self):
        started = time.monotonic()
        last_emit = [0.0]

        def cb(data):
            now = time.monotonic()
            # Avoid flooding the GUI event queue during large downloads.
            if now - last_emit[0] < 0.08 and data.get("progress") != data.get("max"):
                return
            last_emit[0] = now
            total = int(data.get("max", 0) or 0)
            current = int(data.get("progress", 0) or 0)
            percent = int(current * 100 / total) if total else 0
            status = str(data.get("setStatus", "Загрузка..."))
            if total and current:
                elapsed = max(0.1, now - started)
                eta = int(max(0, total - current) / (current / elapsed))
                status += f" • {percent}% • осталось ~{eta} сек."
            elif total:
                status += f" • {percent}%"
            self.progress.emit(max(0, min(100, percent)), status)
        return cb

    def run(self):
        try:
            result = self.action(*self.args, self.callback(), self.progress)
            self.done.emit(result)
        except Exception as exc:
            logging.exception("Background task failed")
            self.failed.emit(f"{exc}\n\nПодробности записаны в {LOG_FILE}")


def get_release_versions():
    if not mcl:
        raise RuntimeError("Не установлена minecraft-launcher-lib. Проверь requirements.txt.")
    return [v["id"] for v in mcl.utils.get_version_list() if v.get("type") == "release"]


def fetch_versions_task(use_cache, callback, progress_signal):
    if use_cache:
        try:
            cached = json.loads(VERSION_CACHE.read_text(encoding="utf-8"))
            if time.time() - float(cached.get("timestamp", 0)) < CACHE_SECONDS:
                return cached.get("versions", [])
        except (OSError, ValueError, TypeError, AttributeError):
            pass
    versions = get_release_versions()
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = VERSION_CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"timestamp": time.time(), "versions": versions}), encoding="utf-8")
    tmp.replace(VERSION_CACHE)
    return versions


def instance_dir(version, loader):
    safe = "".join(c for c in f"{version}-{loader.lower()}" if c.isalnum() or c in "-._")
    return MC_DIR / "instances" / safe


def install_game(version, loader, callback, progress_signal):
    if not mcl:
        raise RuntimeError("Библиотека minecraft-launcher-lib не установлена.")
    game_dir = instance_dir(version, loader)
    game_dir.mkdir(parents=True, exist_ok=True)
    if loader == "Vanilla":
        mcl.install.install_minecraft_version(version, str(game_dir), callback=callback)
    elif loader == "Fabric":
        mcl.fabric.install_fabric(version, str(game_dir), callback=callback)
    elif loader == "Forge":
        forge_ver = mcl.forge.find_forge_version(version)
        if not forge_ver:
            raise RuntimeError(f"Для Minecraft {version} не найден доступный Forge.")
        mcl.forge.install_forge_version(forge_ver, str(game_dir), callback=callback)
    else:
        raise RuntimeError("Неизвестный загрузчик.")
    return f"Установлен профиль {version} ({loader})."


def launch_game(version, loader, username, memory):
    if not mcl:
        raise RuntimeError("Библиотека minecraft-launcher-lib не установлена.")
    username = username.strip()
    if not username:
        raise RuntimeError("Сначала введи или выбери свой ник.")
    if not re.fullmatch(r"[A-Za-z0-9_]{3,16}", username):
        raise RuntimeError("Ник должен содержать 3–16 символов: латинские буквы, цифры и _.")
    game_dir = instance_dir(version, loader)
    installed = mcl.utils.get_installed_versions(str(game_dir))
    ids = [item.get("id", "") for item in installed]
    if loader == "Vanilla":
        game_id = version if version in ids else None
    elif loader == "Fabric":
        matches = [item for item in ids if item.startswith("fabric-loader-") and item.endswith("-" + version)]
        game_id = matches[0] if matches else None
    else:
        matches = [item for item in ids if "forge" in item.lower() and version in item]
        game_id = matches[0] if matches else None
    if not game_id:
        raise RuntimeError("Эта версия ещё не установлена. Сначала нажми «Установить версию».")
    options = {
        "username": username,
        "uuid": "00000000-0000-0000-0000-000000000000",
        "token": "",
        "jvmArguments": [f"-Xmx{max(1024, int(memory))}M", "-Xms512M"],
        "launcherName": APP_NAME,
        "launcherVersion": APP_VERSION,
    }
    command = mcl.command.get_minecraft_command(game_id, str(game_dir), options)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    game_log = LOG_DIR / f"minecraft-{int(time.time())}.log"
    log_handle = open(game_log, "w", encoding="utf-8", errors="replace")
    creationflags = 0
    startupinfo = None
    if sys.platform == "win32":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0
    try:
        subprocess.Popen(
            command, cwd=str(game_dir), stdin=subprocess.DEVNULL,
            stdout=log_handle, stderr=subprocess.STDOUT,
            creationflags=creationflags, startupinfo=startupinfo,
            close_fds=(sys.platform != "win32"),
        )
    except Exception:
        log_handle.close()
        raise
    # The child process owns the duplicated file handle on Windows.
    log_handle.close()
    return str(game_log)


def install_modrinth_project(project, mc_version, loader, target_dir, callback, progress_signal):
    loaders = [loader.lower()]
    query = urllib.parse.urlencode({
        "game_versions": json.dumps([mc_version]),
        "loaders": json.dumps(loaders),
    })
    url = f"https://api.modrinth.com/v2/project/{project}/version?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=30) as response:
        versions = json.loads(response.read().decode("utf-8"))
    if not versions:
        raise RuntimeError(f"Для {project} нет файла под {mc_version} / {loader}.")
    files = versions[0].get("files", [])
    if not files:
        raise RuntimeError("Modrinth не вернул файл мода.")
    file_info = next((f for f in files if f.get("primary")), files[0])
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / file_info["filename"]
    temp_dest = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(file_info["url"], headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=60) as response, open(temp_dest, "wb") as out:
        total = int(response.headers.get("Content-Length", 0) or 0)
        downloaded = 0
        started = time.monotonic()
        while True:
            chunk = response.read(128 * 1024)
            if not chunk:
                break
            out.write(chunk)
            downloaded += len(chunk)
            percent = int(downloaded * 100 / total) if total else 0
            progress_signal.emit(percent, f"{file_info['filename']} • {percent}%")
        out.flush()
        os.fsync(out.fileno())
    temp_dest.replace(dest)
    return f"Установлен {file_info['filename']}."


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.cfg = load_config()
        self.task = None
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.resize(1120, 760)
        self.setMinimumSize(980, 680)
        self.setStyleSheet("""
        QMainWindow, QWidget { background:#0a0d13; color:#edf1f8; font-family:'Segoe UI'; font-size:14px; }
        QFrame#sidebar { background:#0e131d; border:1px solid #202a39; border-radius:18px; }
        QFrame#panel { background:#121a27; border:1px solid #263348; border-radius:15px; }
        QLabel#muted { color:#91a0b5; }
        QLabel#eyebrow { color:#e45a6a; font-size:11px; font-weight:800; letter-spacing:2px; }
        QLabel#pageTitle { font-size:25px; font-weight:800; }
        QPushButton { background:#1b2636; color:#eaf0f8; border:1px solid #2b3a50; border-radius:10px; padding:11px 15px; font-weight:600; }
        QPushButton:hover { background:#26364b; border-color:#d94b60; }
        QPushButton:disabled { color:#667387; background:#141b26; }
        QPushButton#primary { background:#d63850; border:0; color:white; font-weight:800; }
        QPushButton#primary:hover { background:#ed4961; }
        QPushButton#nav { text-align:left; padding:13px 15px; background:transparent; border:0; color:#9eabc0; }
        QPushButton#nav:checked { background:#281923; color:#ff7182; border-left:3px solid #e0445b; }
        QComboBox, QLineEdit, QSpinBox { background:#0b111b; border:1px solid #2b3a50; border-radius:9px; padding:10px; color:#fff; selection-background-color:#d63850; }
        QComboBox QAbstractItemView { background:#111a27; color:#fff; selection-background-color:#a92d43; }
        QListWidget { background:#0b111b; border:1px solid #2b3a50; border-radius:9px; padding:6px; }
        QProgressBar { background:#0b111b; border:1px solid #2b3a50; border-radius:7px; text-align:center; height:18px; color:white; }
        QProgressBar::chunk { background:#d63850; border-radius:6px; }
        QCheckBox { spacing:9px; color:#dce4ef; }
        QCheckBox::indicator { width:17px; height:17px; }
        """)
        self._build_shell()
        self._build_pages()
        self.show_page(0)
        self.refresh_versions()

    def panel(self, layout):
        frame = QFrame()
        frame.setObjectName("panel")
        frame.setLayout(layout)
        return frame

    def _build_shell(self):
        root = QWidget()
        self.setCentralWidget(root)
        outer = QHBoxLayout(root)
        outer.setContentsMargins(18, 18, 18, 16)
        outer.setSpacing(16)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(205)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 18, 14, 16)
        side.setSpacing(8)
        logo = QLabel("CARI<span style='color:#ef5268'>LAUNCHER</span>")
        logo.setTextFormat(Qt.RichText)
        logo.setStyleSheet("font-size:18px;font-weight:900;letter-spacing:1px")
        side.addWidget(logo)
        ver = QLabel("MINECRAFT JAVA • DESKTOP")
        ver.setObjectName("eyebrow")
        side.addWidget(ver)
        side.addSpacing(22)
        self.nav_buttons = []
        for label, index in [
            ("⌂   Главная", 0), ("✦   Оптимизация", 1),
            ("▦   Моды / FPS", 2), ("⚙   Настройки", 3),
        ]:
            button = QPushButton(label)
            button.setObjectName("nav")
            button.setCheckable(True)
            button.clicked.connect(lambda checked=False, i=index: self.show_page(i))
            side.addWidget(button)
            self.nav_buttons.append(button)
        side.addStretch()
        self.side_status = QLabel("●  ГОТОВ К РАБОТЕ")
        self.side_status.setStyleSheet("color:#83d6a4;font-size:11px;font-weight:800")
        side.addWidget(self.side_status)
        side.addWidget(QLabel(f"Версия {APP_VERSION}"))
        outer.addWidget(sidebar)

        content = QVBoxLayout()
        content.setSpacing(12)
        top = QHBoxLayout()
        self.page_title = QLabel("Главная")
        self.page_title.setObjectName("pageTitle")
        top.addWidget(self.page_title)
        top.addStretch()
        self.status = QLabel("ГОТОВ К РАБОТЕ")
        self.status.setStyleSheet("color:#83d6a4;font-weight:800;letter-spacing:1px")
        top.addWidget(self.status)
        content.addLayout(top)
        self.pages = QStackedWidget()
        content.addWidget(self.pages, 1)
        bottom = QVBoxLayout()
        self.progress = QProgressBar()
        self.progress.setValue(0)
        self.progress_text = QLabel("Ожидание действий")
        self.progress_text.setObjectName("muted")
        bottom.addWidget(self.progress)
        bottom.addWidget(self.progress_text)
        content.addLayout(bottom)
        outer.addLayout(content, 1)
        self.show_page(0)

    def _build_pages(self):
        self._build_play_page()
        self._build_optimization_page()
        self._build_mods_page()
        self._build_settings_page()

    def _build_play_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setSpacing(13)

        hero = QVBoxLayout()
        eyebrow = QLabel("ТВОЯ ИГРА. ТВОИ ПРАВИЛА.")
        eyebrow.setObjectName("eyebrow")
        hero.addWidget(eyebrow)
        heading = QLabel("Запускай Minecraft")
        heading.setStyleSheet("font-size:27px;font-weight:900")
        hero.addWidget(heading)
        desc = QLabel("Выбери версию, загрузчик и собственный игровой ник.")
        desc.setObjectName("muted")
        hero.addWidget(desc)
        layout.addWidget(self.panel(hero))

        play_grid = QGridLayout()
        play_grid.setSpacing(12)
        self.version = QComboBox()
        self.version.setEditable(True)
        self.version.setInsertPolicy(QComboBox.NoInsert)
        self.loader = QComboBox()
        self.loader.addItems(["Fabric", "Forge", "Vanilla"])
        self.memory = QComboBox()
        self.memory.addItems(["2048", "3072", "4096", "6144", "8192", "10240", "12288"])
        self.memory.setCurrentText(str(self.cfg.get("memory", "4096")))
        if self.memory.currentIndex() < 0:
            self.memory.setCurrentText("4096")

        play_grid.addWidget(QLabel("ВЕРСИЯ MINECRAFT"), 0, 0)
        play_grid.addWidget(QLabel("ЗАГРУЗЧИК"), 0, 1)
        play_grid.addWidget(self.version, 1, 0)
        play_grid.addWidget(self.loader, 1, 1)
        play_grid.addWidget(QLabel("НИК ИГРОКА"), 2, 0)
        play_grid.addWidget(QLabel("ПАМЯТЬ JAVA (МБ)"), 2, 1)

        nick_row = QHBoxLayout()
        self.nickname = QLineEdit()
        self.nickname.setPlaceholderText("Введи свой ник — автоматически не задаётся")
        self.nickname.setText(str(self.cfg.get("selected_nickname", "")))
        self.nickname.editingFinished.connect(self.save_current_nickname)
        nick_row.addWidget(self.nickname, 1)
        self.nick_select = QComboBox()
        self.nick_select.setMinimumWidth(150)
        self.nick_select.currentTextChanged.connect(self.select_saved_nickname)
        nick_row.addWidget(self.nick_select)
        play_grid.addLayout(nick_row, 3, 0)
        self.memory.setToolTip("Максимальный объём памяти Java для Minecraft.")
        play_grid.addWidget(self.memory, 3, 1)
        layout.addWidget(self.panel(play_grid))

        nick_actions = QHBoxLayout()
        add_nick = QPushButton("＋ Сохранить ник")
        add_nick.clicked.connect(self.save_current_nickname)
        delete_nick = QPushButton("Удалить выбранный")
        delete_nick.clicked.connect(self.delete_selected_nickname)
        nick_actions.addWidget(add_nick)
        nick_actions.addWidget(delete_nick)
        nick_actions.addStretch()
        layout.addLayout(nick_actions)

        actions = QHBoxLayout()
        self.install_button = QPushButton("УСТАНОВИТЬ ВЕРСИЮ")
        self.install_button.clicked.connect(self.install_selected)
        self.play_button = QPushButton("▶  ЗАПУСТИТЬ ИГРУ")
        self.play_button.setObjectName("primary")
        self.play_button.clicked.connect(self.play_selected)
        refresh = QPushButton("↻")
        refresh.setToolTip("Обновить список релизов")
        refresh.clicked.connect(self.refresh_versions)
        actions.addWidget(self.install_button)
        actions.addWidget(self.play_button)
        actions.addWidget(refresh)
        layout.addLayout(actions)

        folders = QGridLayout()
        folder_items = [
            ("Папка профиля", ""), ("Моды", "mods"),
            ("Ресурспаки", "resourcepacks"), ("Скриншоты", "screenshots"),
        ]
        for idx, (label, folder) in enumerate(folder_items):
            button = QPushButton("ОТКРЫТЬ  " + label)
            button.clicked.connect(lambda checked=False, f=folder: self.open_folder(f))
            folders.addWidget(button, idx // 2, idx % 2)
        layout.addWidget(self.panel(folders))
        layout.addStretch()
        self.pages.addWidget(page)
        self._refresh_nickname_controls()

    def _build_optimization_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        intro = QVBoxLayout()
        intro.addWidget(QLabel("Оптимизация CariLauncher"))
        note = QLabel("Настройки ниже влияют на работу самого лаунчера: кэширование, фоновые операции и обслуживание.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        intro.addWidget(note)
        layout.addWidget(self.panel(intro))

        cache_box = QVBoxLayout()
        self.cache_check = QCheckBox("Кэшировать список релизов Minecraft на 6 часов")
        self.cache_check.setChecked(bool(self.cfg.get("version_cache", True)))
        cache_box.addWidget(self.cache_check)
        cache_hint = QLabel("При повторном открытии список версий берётся с диска, а не загружается из сети каждый раз.")
        cache_hint.setObjectName("muted")
        cache_hint.setWordWrap(True)
        cache_box.addWidget(cache_hint)
        layout.addWidget(self.panel(cache_box))

        maintenance = QHBoxLayout()
        clear_cache = QPushButton("ОЧИСТИТЬ КЭШ ВЕРСИЙ")
        clear_cache.clicked.connect(self.clear_version_cache)
        open_logs = QPushButton("ОТКРЫТЬ ПАПКУ ЛОГОВ")
        open_logs.clicked.connect(self.open_logs)
        maintenance.addWidget(clear_cache)
        maintenance.addWidget(open_logs)
        layout.addLayout(maintenance)

        details = QVBoxLayout()
        details.addWidget(QLabel("Что оптимизировано в этой версии"))
        for text in [
            "Загрузка списка версий выполняется в отдельном потоке — окно не зависает.",
            "Кэш релизов уменьшает повторные сетевые запросы и ускоряет открытие.",
            "Обновления индикатора прогресса ограничены, чтобы не перегружать интерфейс.",
            "После фоновых задач освобождается неиспользуемая память Python.",
            "Одновременно запускается только одна тяжёлая операция.",
        ]:
            line = QLabel("•  " + text)
            line.setObjectName("muted")
            line.setWordWrap(True)
            details.addWidget(line)
        layout.addWidget(self.panel(details))
        layout.addStretch()
        self.pages.addWidget(page)

    def _build_mods_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        title = QLabel("Моды и FPS")
        title.setStyleSheet("font-size:20px;font-weight:800")
        layout.addWidget(title)
        note = QLabel("Устанавливаются только файлы, совместимые с выбранной версией Minecraft и загрузчиком.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.mods_list = QListWidget()
        self.mods_list.setSelectionMode(QAbstractItemView.NoSelection)
        self.mods_list.addItems([
            "Sodium — оптимизация рендеринга (Fabric)",
            "Embeddium — оптимизация рендеринга (Forge)",
            "Lithium — оптимизация игровой логики (Fabric)",
            "FerriteCore — снижение расхода памяти",
            "ImmediatelyFast — ускорение отрисовки (Fabric)",
        ])
        layout.addWidget(self.panel_with_widget(self.mods_list), 1)
        install = QPushButton("УСТАНОВИТЬ РЕКОМЕНДОВАННЫЙ НАБОР")
        install.setObjectName("primary")
        install.clicked.connect(self.install_optimization)
        layout.addWidget(install)
        layout.addStretch()
        self.pages.addWidget(page)

    def panel_with_widget(self, widget):
        frame = QFrame()
        frame.setObjectName("panel")
        lay = QVBoxLayout(frame)
        lay.addWidget(widget)
        return frame

    def _build_settings_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        key_title = QLabel("Игровые настройки CariHelper")
        key_title.setStyleSheet("font-size:18px;font-weight:800")
        layout.addWidget(key_title)
        self.keybind = QLineEdit(str(self.cfg.get("keybind", "0")))
        self.keybind.setPlaceholderText("Например: R")
        layout.addWidget(QLabel("Клавиша открытия игрового меню"))
        layout.addWidget(self.keybind)
        key_note = QLabel("Примечание: значение сохраняется в настройках лаунчера. Для реального изменения клавиши внутри Minecraft нужен отдельный установленный мод CariHelper.")
        key_note.setObjectName("muted")
        key_note.setWordWrap(True)
        layout.addWidget(key_note)
        save = QPushButton("СОХРАНИТЬ НАСТРОЙКИ")
        save.setObjectName("primary")
        save.clicked.connect(self.save_settings)
        layout.addWidget(save)
        note = QLabel(
            "Офлайн-профиль: этот лаунчер пока не выполняет вход Microsoft. "
            "Для серверов с обязательной лицензией потребуется отдельная безопасная авторизация."
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        self.pages.addWidget(page)

    def show_page(self, index):
        if not hasattr(self, "pages") or index >= self.pages.count():
            return
        self.pages.setCurrentIndex(index)
        titles = ["Главная", "Оптимизация лаунчера", "Моды / FPS", "Настройки"]
        self.page_title.setText(titles[index])
        for i, button in enumerate(self.nav_buttons):
            button.setChecked(i == index)

    def _refresh_nickname_controls(self):
        if not hasattr(self, "nick_select"):
            return
        self.nick_select.blockSignals(True)
        self.nick_select.clear()
        self.nick_select.addItems(self.cfg.get("nicknames", []))
        current = self.nickname.text().strip()
        if current in self.cfg.get("nicknames", []):
            self.nick_select.setCurrentText(current)
        self.nick_select.blockSignals(False)

    def select_saved_nickname(self, value):
        if value:
            self.nickname.setText(value)
            self.cfg["selected_nickname"] = value
            save_config(self.cfg)

    def save_current_nickname(self):
        name = self.nickname.text().strip()
        if not name:
            return
        if not 3 <= len(name) <= 16 or not name.replace("_", "").isalnum():
            QMessageBox.warning(self, "Неверный ник", "Используй 3–16 символов: латинские буквы, цифры и _.")
            return
        names = self.cfg.setdefault("nicknames", [])
        if name not in names:
            names.append(name)
        self.cfg["selected_nickname"] = name
        save_config(self.cfg)
        self._refresh_nickname_controls()

    def delete_selected_nickname(self):
        selected = self.nick_select.currentText().strip() or self.nickname.text().strip()
        if not selected or selected not in self.cfg.get("nicknames", []):
            QMessageBox.information(self, "Ники", "Выбери сохранённый ник для удаления.")
            return
        self.cfg["nicknames"] = [n for n in self.cfg["nicknames"] if n != selected]
        if self.cfg.get("selected_nickname") == selected:
            self.cfg["selected_nickname"] = ""
        if self.nickname.text().strip() == selected:
            self.nickname.clear()
        save_config(self.cfg)
        self._refresh_nickname_controls()

    def refresh_versions(self):
        if not mcl:
            QMessageBox.critical(self, "Нет библиотеки", "Установи зависимости из requirements.txt.")
            return
        if self.task and self.task.isRunning():
            return
        self.version.clear()
        self.version.addItem("Загрузка релизов…")
        self.start_task(fetch_versions_task, bool(self.cfg.get("version_cache", True)))

    def start_task(self, action, *args):
        if self.task and self.task.isRunning():
            QMessageBox.information(self, "Задача выполняется", "Дождись завершения текущей операции.")
            return False
        self.progress.setValue(0)
        self.status.setText("ВЫПОЛНЯЕТСЯ")
        self.side_status.setText("●  ВЫПОЛНЯЕТСЯ")
        self.side_status.setStyleSheet("color:#f0c16a;font-size:11px;font-weight:800")
        self.task = Task(action, *args)
        self.task.progress.connect(self.on_progress)
        self.task.done.connect(self.on_done)
        self.task.failed.connect(self.on_failed)
        self.task.start()
        self._set_busy(True)
        return True

    def _set_busy(self, busy):
        self.install_button.setEnabled(not busy)
        self.play_button.setEnabled(not busy)

    def install_selected(self):
        version = self.version.currentText().strip()
        loader = self.loader.currentText()
        if not version or version.startswith("Загрузка"):
            return
        self.start_task(install_game, version, loader)

    def play_selected(self):
        version = self.version.currentText().strip()
        nickname = self.nickname.text().strip()
        if not nickname:
            QMessageBox.warning(self, "Нужен ник", "Введи свой ник или выбери сохранённый. Автоматический ник не используется.")
            self.nickname.setFocus()
            return
        try:
            log_path = launch_game(version, self.loader.currentText(), nickname, self.memory.currentText())
            if nickname not in self.cfg.get("nicknames", []):
                self.cfg.setdefault("nicknames", []).append(nickname)
            self.cfg["selected_nickname"] = nickname
            self.cfg["memory"] = self.memory.currentText()
            save_config(self.cfg)
            self._refresh_nickname_controls()
            self.status.setText("ИГРА ЗАПУЩЕНА")
            self.side_status.setText("●  ИГРА ЗАПУЩЕНА")
            self.progress_text.setText(f"Лог игры: {log_path}")
        except Exception as exc:
            logging.exception("Game launch failed")
            QMessageBox.critical(self, "Не удалось запустить", str(exc))

    def install_optimization(self):
        version = self.version.currentText().strip()
        loader = self.loader.currentText()
        if not version or version.startswith("Загрузка"):
            QMessageBox.warning(self, "Версия не выбрана", "Сначала выбери версию Minecraft.")
            return
        if loader == "Vanilla":
            QMessageBox.information(self, "Выбери загрузчик", "Для модов оптимизации выбери Fabric или Forge.")
            return

        def worker(callback, progress_signal):
            target = instance_dir(version, loader) / "mods"
            projects = ["sodium"] if loader == "Fabric" else ["embeddium"]
            if loader == "Fabric":
                projects += ["lithium", "ferrite-core", "immediatelyfast"]
            else:
                projects += ["ferrite-core"]
            installed, skipped = [], []
            for project in projects:
                try:
                    installed.append(install_modrinth_project(
                        project, version, loader, target, callback, progress_signal
                    ))
                except Exception as exc:
                    skipped.append(f"{project}: {exc}")
                    logging.warning("Mod %s skipped: %s", project, exc)
            summary = "\\n".join(installed)
            if skipped:
                summary += "\\nПропущено:\\n" + "\\n".join(skipped)
            if not installed:
                raise RuntimeError(summary or "Не удалось установить моды.")
            return summary

        self.start_task(worker)

    def clear_version_cache(self):
        try:
            VERSION_CACHE.unlink(missing_ok=True)
            QMessageBox.information(self, "Кэш очищен", "Кэш версий Minecraft удалён.")
        except OSError as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))

    def open_logs(self):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self._open_path(LOG_DIR)

    def open_folder(self, sub):
        path = instance_dir(self.version.currentText().strip() or "default", self.loader.currentText())
        if sub:
            path = path / sub
        path.mkdir(parents=True, exist_ok=True)
        self._open_path(path)

    def _open_path(self, path):
        try:
            if sys.platform == "win32":
                os.startfile(str(path))
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(path)])
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            QMessageBox.warning(self, "Не удалось открыть папку", str(exc))

    def save_settings(self):
        self.cfg["memory"] = self.memory.currentText()
        self.cfg["keybind"] = self.keybind.text().strip() or "0"
        self.cfg["version_cache"] = self.cache_check.isChecked()
        self.cfg["selected_nickname"] = self.nickname.text().strip()
        save_config(self.cfg)
        QMessageBox.information(self, "Сохранено", "Настройки CariLauncher сохранены.")

    def on_progress(self, percent, message):
        self.progress.setValue(percent)
        self.progress_text.setText(message)

    def on_done(self, result):
        self._set_busy(False)
        self.progress.setValue(100)
        if isinstance(result, list):
            previous = self.version.currentText()
            self.version.clear()
            self.version.addItems(result)
            if previous in result:
                self.version.setCurrentText(previous)
            elif "1.21.11" in result:
                self.version.setCurrentText("1.21.11")
            elif result:
                self.version.setCurrentIndex(0)
            self.progress_text.setText(f"Найдено релизов: {len(result)}")
            self.status.setText("СПИСОК ВЕРСИЙ ГОТОВ")
        else:
            self.progress_text.setText(str(result or "Готово"))
            self.status.setText("ГОТОВО")
        self.side_status.setText("●  ГОТОВ К РАБОТЕ")
        self.side_status.setStyleSheet("color:#83d6a4;font-size:11px;font-weight:800")
        gc.collect()

    def on_failed(self, message):
        self._set_busy(False)
        self.status.setText("ОШИБКА")
        self.side_status.setText("●  ОШИБКА")
        self.side_status.setStyleSheet("color:#ff7585;font-size:11px;font-weight:800")
        self.progress_text.setText("Операция завершилась с ошибкой. Подробности — в папке логов.")
        gc.collect()
        QMessageBox.critical(self, "Ошибка операции", message)


if __name__ == "__main__":
    setup_logging()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setFont(QFont("Segoe UI", 10))
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
