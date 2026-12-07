import json, os, sys, time, traceback, urllib.parse, urllib.request
from pathlib import Path

try:
    import minecraft_launcher_lib as mcl
except ImportError:
    mcl = None

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QComboBox, QLineEdit, QProgressBar, QTabWidget, QListWidget,
    QMessageBox, QFrame, QGridLayout)

APP_NAME = "CariLauncher"
MC_DIR = Path.home() / ".cari-launcher" / "game"
CONFIG = Path.home() / ".cari-launcher" / "settings.json"


def load_config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {"username": "Player", "memory": "4096", "keybind": "0"}


def save_config(data):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(data, indent=2), encoding="utf-8")


class Task(QThread):
    progress = Signal(int, str)
    done = Signal(str)
    failed = Signal(str)

    def __init__(self, action, *args):
        super().__init__(); self.action = action; self.args = args

    def callback(self):
        started = time.time()
        def cb(data):
            total = int(data.get("max", 0) or 0)
            current = int(data.get("progress", 0) or 0)
            percent = int(current * 100 / total) if total else 0
            status = str(data.get("setStatus", "Загрузка..."))
            if total and current:
                elapsed = max(0.1, time.time() - started)
                eta = int((total - current) / (current / elapsed))
                status += f" • {percent}% • осталось ~{eta} сек."
            elif total:
                status += f" • {percent}%"
            self.progress.emit(max(0, min(100, percent)), status)
        return cb

    def run(self):
        try:
            self.action(*self.args, self.callback(), self.progress)
            self.done.emit("Готово")
        except Exception as e:
            self.failed.emit(f"{e}\n\n{traceback.format_exc()}")


def get_release_versions():
    if not mcl: return []
    return [v["id"] for v in mcl.utils.get_version_list() if v.get("type") == "release"]


def instance_dir(version, loader):
    safe = "".join(c for c in f"{version}-{loader.lower()}" if c.isalnum() or c in "-._")
    return MC_DIR / "instances" / safe


def install_game(version, loader, callback, progress_signal):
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
        raise RuntimeError("Неизвестный загрузчик")
    return "Установлена отдельная папка профиля: " + str(game_dir)


def launch_game(version, loader, username, memory):
    if not mcl: raise RuntimeError("Библиотека minecraft-launcher-lib не установлена")
    game_dir = instance_dir(version, loader)
    installed = mcl.utils.get_installed_versions(str(game_dir))
    ids = [item.get("id", "") for item in installed]
    if loader == "Vanilla":
        game_id = version
    elif loader == "Fabric":
        matches = [item for item in ids if item.startswith("fabric-loader-") and item.endswith("-" + version)]
        game_id = matches[0] if matches else None
    else:
        matches = [item for item in ids if "forge" in item.lower() and version in item]
        game_id = matches[0] if matches else None
    if not game_id:
        raise RuntimeError("Эта версия ещё не установлена. Сначала нажми «Установить версию».")
    options = {
        "username": username or "Player",
        "uuid": "00000000-0000-0000-0000-000000000000",
        "token": "",
        "jvmArguments": [f"-Xmx{max(1024, int(memory))}M", "-Xms512M"],
        "launcherName": APP_NAME,
        "launcherVersion": "1.0.0"
    }
    command = mcl.command.get_minecraft_command(game_id, str(game_dir), options)
    import subprocess
    subprocess.Popen(command, cwd=str(game_dir))


def install_modrinth_project(project, mc_version, loader, target_dir):
    """Install the newest matching Modrinth file. Returns a human-readable result."""
    loaders = [loader.lower()]
    query = urllib.parse.urlencode({"game_versions": json.dumps([mc_version]), "loaders": json.dumps(loaders)})
    url = f"https://api.modrinth.com/v2/project/{project}/version?{query}"
    req = urllib.request.Request(url, headers={"User-Agent": "CariLauncher/1.0 (launcher)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        versions = json.loads(r.read().decode("utf-8"))
    if not versions:
        raise RuntimeError(f"Для {project} нет файла под {mc_version} / {loader}.")
    files = versions[0].get("files", [])
    if not files: raise RuntimeError("Modrinth не вернул файл мода")
    file = next((f for f in files if f.get("primary")), files[0])
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / file["filename"]
    req = urllib.request.Request(file["url"], headers={"User-Agent": "CariLauncher/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as out:
        total = int(r.headers.get("Content-Length", 0) or 0); done = 0; start = time.time()
        while True:
            chunk = r.read(128 * 1024)
            if not chunk: break
            out.write(chunk); done += len(chunk)
            pct = int(done * 100 / total) if total else 0
            elapsed = max(0.1, time.time() - start)
            speed = done / elapsed
            eta = int((total - done) / speed) if total and speed else 0
            yield pct, f"{file['filename']} • {pct}% • осталось ~{eta} сек."
    yield 100, f"Установлен {file['filename']}"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__(); self.cfg = load_config(); self.task = None
        self.setWindowTitle(APP_NAME); self.resize(1040, 700); self.setMinimumSize(900, 620)
        self.setStyleSheet("""
        QMainWindow, QWidget { background:#0b0d12; color:#e9edf5; font-family:'Segoe UI'; font-size:14px; }
        QFrame#panel { background:#141923; border:1px solid #252d3b; border-radius:14px; }
        QLabel#muted { color:#8d98aa; }
        QPushButton { background:#202938; color:#f4f6fb; border:1px solid #303b4e; border-radius:9px; padding:11px 16px; }
        QPushButton:hover { background:#2b384b; border-color:#e34b58; }
        QPushButton#primary { background:#c92e42; border:0; font-weight:700; }
        QPushButton#primary:hover { background:#e13b50; }
        QComboBox, QLineEdit { background:#0e131c; border:1px solid #303b4e; border-radius:8px; padding:10px; color:#fff; }
        QTabWidget::pane { border:1px solid #252d3b; border-radius:12px; top:-1px; }
        QTabBar::tab { background:#111722; padding:12px 20px; margin-right:4px; border-radius:8px; color:#aab4c4; }
        QTabBar::tab:selected { background:#c92e42; color:white; }
        QListWidget { background:#0e131c; border:1px solid #303b4e; border-radius:8px; padding:6px; }
        QProgressBar { background:#0e131c; border:1px solid #303b4e; border-radius:7px; text-align:center; height:18px; }
        QProgressBar::chunk { background:#d83b50; border-radius:6px; }
        """)
        root = QWidget(); self.setCentralWidget(root); layout = QVBoxLayout(root); layout.setContentsMargins(24,20,24,20); layout.setSpacing(16)
        header = QHBoxLayout(); brand = QVBoxLayout()
        title = QLabel("CARI<span style='color:#e5485b'>LAUNCHER</span>"); title.setTextFormat(Qt.RichText); title.setStyleSheet("font-size:28px;font-weight:900;letter-spacing:2px")
        sub = QLabel("Minecraft Java • версии, моды и оптимизация"); sub.setObjectName("muted")
        brand.addWidget(title); brand.addWidget(sub); header.addLayout(brand); header.addStretch()
        self.status = QLabel("ГОТОВ К РАБОТЕ"); self.status.setStyleSheet("color:#8ee0ad;font-weight:700;letter-spacing:1px")
        header.addWidget(self.status); layout.addLayout(header)
        self.tabs = QTabWidget(); layout.addWidget(self.tabs)
        self.build_play_tab(); self.build_mods_tab(); self.build_settings_tab()
        self.progress = QProgressBar(); self.progress.setValue(0); layout.addWidget(self.progress)
        self.progress_text = QLabel("Ожидание действий"); self.progress_text.setObjectName("muted"); layout.addWidget(self.progress_text)
        self.refresh_versions()

    def panel(self, layout):
        frame = QFrame(); frame.setObjectName("panel"); frame.setLayout(layout); return frame

    def build_play_tab(self):
        tab = QWidget(); l = QVBoxLayout(tab); l.setSpacing(14)
        intro = QVBoxLayout(); intro.addWidget(QLabel("Запуск игры")); intro.addWidget(QLabel("Выбери релиз Minecraft и загрузчик. Снапшоты не показываются."), 0)
        l.addWidget(self.panel(intro))
        grid = QGridLayout(); grid.setSpacing(12)
        self.version = QComboBox(); self.version.setEditable(True); self.version.setInsertPolicy(QComboBox.NoInsert)
        self.loader = QComboBox(); self.loader.addItems(["Fabric", "Forge", "Vanilla"])
        self.username = QLineEdit(self.cfg.get("username", "Player")); self.username.setPlaceholderText("Имя игрока")
        self.memory = QComboBox(); self.memory.addItems(["2048", "3072", "4096", "6144", "8192"]); self.memory.setCurrentText(self.cfg.get("memory", "4096"))
        grid.addWidget(QLabel("Версия Minecraft"),0,0); grid.addWidget(QLabel("Загрузчик"),0,1)
        grid.addWidget(self.version,1,0); grid.addWidget(self.loader,1,1)
        grid.addWidget(QLabel("Имя игрока (офлайн-профиль)"),2,0); grid.addWidget(QLabel("Память (МБ)"),2,1)
        grid.addWidget(self.username,3,0); grid.addWidget(self.memory,3,1)
        l.addWidget(self.panel(grid))
        buttons = QHBoxLayout(); install = QPushButton("УСТАНОВИТЬ ВЕРСИЮ"); install.setObjectName("primary"); install.clicked.connect(self.install_selected)
        play = QPushButton("ЗАПУСТИТЬ ИГРУ"); play.clicked.connect(self.play_selected)
        refresh = QPushButton("ОБНОВИТЬ СПИСОК"); refresh.clicked.connect(self.refresh_versions)
        buttons.addWidget(install); buttons.addWidget(play); buttons.addWidget(refresh); l.addLayout(buttons)
        dirs = QGridLayout()
        for label, folder in [("Папка игры", ""), ("Моды", "mods"), ("Ресурспаки", "resourcepacks"), ("Скриншоты", "screenshots")]:
            b = QPushButton("ОТКРЫТЬ: " + label); b.clicked.connect(lambda checked=False, f=folder: self.open_folder(f)); dirs.addWidget(b, dirs.rowCount()//2, dirs.rowCount()%2)
        l.addWidget(self.panel(dirs)); l.addStretch(); self.tabs.addTab(tab,"Главная")

    def build_mods_tab(self):
        tab = QWidget(); l = QVBoxLayout(tab)
        l.addWidget(QLabel("Оптимизация и моды"))
        note = QLabel("Моды скачиваются только если для выбранной версии и загрузчика найден совместимый файл."); note.setObjectName("muted"); l.addWidget(note)
        self.mods_list = QListWidget(); self.mods_list.addItems(["Sodium / Embeddium — оптимизация рендеринга", "Lithium — оптимизация логики (Fabric)", "FerriteCore — экономия памяти", "ImmediatelyFast — ускорение отрисовки"]); l.addWidget(self.mods_list)
        row = QHBoxLayout(); b = QPushButton("УСТАНОВИТЬ РЕКОМЕНДОВАННУЮ ОПТИМИЗАЦИЮ"); b.setObjectName("primary"); b.clicked.connect(self.install_optimization); row.addWidget(b); l.addLayout(row)
        info = QLabel("Для Fabric устанавливается Sodium. Для Forge используется Embeddium. Остальные моды ставятся только при наличии совместимой версии."); info.setWordWrap(True); info.setObjectName("muted"); l.addWidget(info)
        self.tabs.addTab(tab,"Моды / FPS")

    def build_settings_tab(self):
        tab = QWidget(); l = QVBoxLayout(tab); l.addWidget(QLabel("Настройки CariLauncher"))
        self.keybind = QLineEdit(self.cfg.get("keybind", "0")); self.keybind.setPlaceholderText("Например: 0")
        l.addWidget(QLabel("Клавиша открытия игрового меню CariHelper")); l.addWidget(self.keybind)
        save = QPushButton("СОХРАНИТЬ НАСТРОЙКИ"); save.setObjectName("primary"); save.clicked.connect(self.save_settings); l.addWidget(save)
        self.auth_note = QLabel("Важно: сейчас используется офлайн-профиль. Для входа на серверы, требующие лицензионную авторизацию Microsoft, потребуется добавить безопасный Microsoft OAuth."); self.auth_note.setWordWrap(True); self.auth_note.setObjectName("muted"); l.addWidget(self.auth_note)
        l.addStretch(); self.tabs.addTab(tab,"Настройки")

    def refresh_versions(self):
        try:
            versions = get_release_versions()
            self.version.clear(); self.version.addItems(versions)
            if "1.21.11" in versions: self.version.setCurrentText("1.21.11")
            elif versions: self.version.setCurrentIndex(0)
            self.status.setText(f"НАЙДЕНО РЕЛИЗОВ: {len(versions)}")
        except Exception as e: QMessageBox.warning(self,"Ошибка",str(e))

    def start_task(self, action, *args):
        if self.task and self.task.isRunning(): return
        self.progress.setValue(0); self.status.setText("ВЫПОЛНЯЕТСЯ")
        self.task = Task(action,*args); self.task.progress.connect(self.on_progress); self.task.done.connect(self.on_done); self.task.failed.connect(self.on_failed); self.task.start()

    def install_selected(self):
        if not mcl: return QMessageBox.critical(self,"Нет библиотеки","Установи зависимости из requirements.txt")
        v = self.version.currentText().strip(); loader = self.loader.currentText()
        if not v: return
        self.start_task(install_game,v,loader)

    def play_selected(self):
        try:
            launch_game(self.version.currentText().strip(), self.loader.currentText(), self.username.text().strip(), self.memory.currentText())
            self.status.setText("ИГРА ЗАПУЩЕНА")
        except Exception as e: QMessageBox.critical(self,"Не удалось запустить",str(e))

    def install_optimization(self):
        v = self.version.currentText().strip(); loader = self.loader.currentText()
        if loader == "Vanilla": return QMessageBox.information(self,"Выбери загрузчик","Для модов выбери Fabric или Forge.")
        def worker(callback, progress_signal):
            target = instance_dir(v, loader) / "mods"
            projects = ["sodium" if loader == "Fabric" else "embeddium"]
            if loader == "Fabric": projects += ["lithium", "ferrite-core", "immediatelyfast"]
            else: projects += ["ferrite-core"]
            for project in projects:
                try:
                    for pct, msg in install_modrinth_project(project,v,loader,target):
                        progress_signal.emit(pct,msg)
                except Exception as e:
                    progress_signal.emit(0,f"Пропущен {project}: {e}")
            # minecraft-launcher-lib uses the actual version id; use that version's mods folder.
        self.start_task(worker)

    def version_id(self, v, loader):
        if loader == "Vanilla": return v
        if loader == "Fabric":
            try:
                return mcl.fabric.get_fabric_version(v)
            except Exception: return v
        return v

    def open_folder(self, sub):
        path = instance_dir(self.version.currentText().strip() or "default", self.loader.currentText()) / sub if sub else instance_dir(self.version.currentText().strip() or "default", self.loader.currentText())
        path.mkdir(parents=True,exist_ok=True)
        try:
            if sys.platform == "win32": os.startfile(str(path))
            elif sys.platform == "darwin": os.system(f'open "{path}"')
            else: os.system(f'xdg-open "{path}"')
        except Exception as e: QMessageBox.warning(self,"Не удалось открыть папку",str(e))

    def save_settings(self):
        self.cfg.update({"username":self.username.text().strip() or "Player","memory":self.memory.currentText(),"keybind":self.keybind.text().strip() or "0"})
        save_config(self.cfg); QMessageBox.information(self,"Сохранено","Настройки CariLauncher сохранены.")

    def on_progress(self,pct,msg): self.progress.setValue(pct); self.progress_text.setText(msg)
    def on_done(self,msg): self.progress.setValue(100); self.progress_text.setText(msg); self.status.setText("ГОТОВО")
    def on_failed(self,msg): self.status.setText("ОШИБКА"); QMessageBox.critical(self,"Ошибка операции",msg)


if __name__ == "__main__":
    app = QApplication(sys.argv); app.setFont(QFont("Segoe UI",10)); w = MainWindow(); w.show(); sys.exit(app.exec())
