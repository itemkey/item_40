from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QStandardPaths, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QProgressBar,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..converters import Target, convert_worker
from ..i18n import tr
from ..social_photos import PHOTO_EXTENSIONS, photo_profiles
from ..tasks import TaskController
from .widgets import button, heading, label


class SocialPhotosPage(QWidget):
    def __init__(self, context):
        super().__init__()
        self.context = context
        self.profiles = photo_profiles()
        self.entries = {}
        self.pending = set()
        self.saved = self.failed = 0
        self.work = None
        self.controller = TaskController(self)
        self.controller.event.connect(self.on_event)
        self.controller.finished.connect(self.on_finished)
        self.setAcceptDrops(True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(heading(tr('Фото для соцсетей'),
                                 tr('Добавьте фотографии или перетащите папку. Профиль применяется ко всей очереди.')))
        controls = QHBoxLayout()
        self.add_button = button(tr('Добавить файлы…'), "file", callback=self.browse)
        self.add_folder_button = button(tr('Добавить папку…'), "folder", callback=self.browse_folder)
        self.remove_button = button(tr('Убрать'), callback=self.remove_selected)
        for control in (self.add_button, self.add_folder_button, self.remove_button):
            controls.addWidget(control)
        controls.addStretch()
        layout.addLayout(controls)

        self.files = QTreeWidget()
        self.files.setHeaderLabels([tr('Файл'), tr('Состояние')])
        self.files.setRootIsDecorated(False)
        self.files.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.files.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.files.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.files.itemSelectionChanged.connect(self.update_controls)
        layout.addWidget(self.files, 1)

        self.options = QWidget()
        form = QFormLayout(self.options)
        form.setContentsMargins(0, 0, 0, 0)
        self.profile = QComboBox()
        for key, profile in self.profiles.items():
            self.profile.addItem(profile.title, key)
        form.addRow(tr('Профиль'), self.profile)
        self.specs = label("", "muted", True)
        form.addRow("", self.specs)
        self.framing = QComboBox()
        self.framing.addItem(tr('Сохранить весь кадр (с полями при необходимости)'), False)
        self.framing.addItem(tr('Заполнить кадр (обрезка по центру)'), True)
        form.addRow(tr('Кадрирование'), self.framing)
        self.background = QComboBox()
        self.background.addItem(tr('Чёрный'), "black")
        self.background.addItem(tr('Белый'), "white")
        form.addRow(tr('Цвет полей и прозрачных участков'), self.background)
        self.profile.currentIndexChanged.connect(self.update_profile)
        self.update_profile()
        layout.addWidget(self.options)

        default = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DownloadLocation))
        default = default / "item-40" / "social-photos"
        self.directory = QLineEdit(context.store.setting("social_photos_output_dir", str(default)), readOnly=True)
        destination = QHBoxLayout()
        destination.addWidget(self.directory, 1)
        self.folder_button = button(tr('Выбрать папку…'), "folder", callback=self.choose_folder)
        self.open_button = button(tr('Открыть папку'), "folder", callback=self.open_folder)
        destination.addWidget(self.folder_button)
        destination.addWidget(self.open_button)
        layout.addLayout(destination)

        actions = QHBoxLayout()
        self.run_button = button(tr('Конвертировать'), "play", True, self.start)
        self.cancel_button = button(tr('Отменить'), "stop", callback=self.controller.cancel)
        actions.addWidget(self.run_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = label("", "muted", True)
        layout.addWidget(self.status)
        self.progress = QProgressBar(textVisible=False)
        layout.addWidget(self.progress)
        self.update_controls()

    def update_profile(self):
        profile = self.profiles[self.profile.currentData()]
        width, height = profile.size
        if profile.aspect_range:
            spec = tr('Ширина до {0} px · соотношение от 3:4 до 1,91:1', width)
        elif profile.preserve_aspect:
            spec = tr('До {0} px по длинной стороне · до 5 МБ', max(profile.size))
        else:
            spec = f"{width} × {height} px"
        self.specs.setText(f"{spec} · {profile.extension.upper()} · sRGB")
        self.framing.setEnabled(not profile.preserve_aspect)

    def update_controls(self):
        busy = self.work is not None
        for control in (self.add_button, self.add_folder_button, self.options, self.folder_button, self.files):
            control.setEnabled(not busy)
        self.remove_button.setEnabled(not busy and bool(self.files.selectedItems()))
        self.run_button.setEnabled(not busy and bool(self.entries))
        self.open_button.setEnabled(Path(self.directory.text()).is_dir())
        self.cancel_button.setVisible(busy)
        self.progress.setVisible(busy)

    def browse(self):
        patterns = " ".join(f"*{extension}" for extension in PHOTO_EXTENSIONS)
        files, _ = QFileDialog.getOpenFileNames(self, tr('Выберите фотографии'),
                                                filter=f"{tr('Изображения')} ({patterns})")
        if files:
            self.add_files(files)

    def browse_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr('Выберите папку с фотографиями'))
        if folder:
            self.add_files([folder])

    def add_files(self, paths):
        if self.work is not None:
            return
        supported = False
        for filename in paths:
            path = Path(filename)
            try:
                children = sorted(path.iterdir()) if path.is_dir() else [path]
                for child in children:
                    if child.suffix.lower() not in PHOTO_EXTENSIONS or not child.is_file():
                        continue
                    supported = True
                    source = str(child.resolve())
                    if source not in self.entries:
                        item = QTreeWidgetItem([child.name, tr('В очереди')])
                        item.setToolTip(0, source)
                        self.files.addTopLevelItem(item)
                        self.entries[source] = item
            except OSError as error:
                self.status.setText(str(error))
                self.update_controls()
                return
        self.status.setText("" if supported else tr('Поддерживаемые изображения не найдены.'))
        self.update_controls()

    def remove_selected(self):
        for item in self.files.selectedItems():
            del self.entries[item.toolTip(0)]
            self.files.takeTopLevelItem(self.files.indexOfTopLevelItem(item))
        self.update_controls()

    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, tr('Папка результатов'), self.directory.text())
        if folder:
            self.directory.setText(folder)
            self.context.store.set_setting("social_photos_output_dir", folder)
            self.update_controls()

    def open_folder(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self.directory.text()))

    def start(self):
        if self.work is not None or not self.entries:
            return
        try:
            folder = Path(self.directory.text()).resolve()
            folder.mkdir(parents=True, exist_ok=True)
            self.work = Path(tempfile.mkdtemp(prefix=".item40-photo-", dir=folder))
        except OSError:
            self.status.setText(tr('Не удалось подготовить папку результатов.'))
            return
        key = self.profile.currentData()
        profile = self.profiles[key]
        target = Target(f"social:{key}", profile.title, profile.extension, "social_photo", key)
        options = {"crop": self.framing.currentData(), "background": self.background.currentData()}
        requests = [(path, target, options) for path in self.entries]
        self.pending = set(self.entries)
        self.saved = self.failed = 0
        for item in self.entries.values():
            item.setText(1, tr('В очереди'))
            item.setToolTip(1, "")
        self.status.setText(tr('Обработка…'))
        self.progress.setRange(0, len(requests))
        self.progress.setValue(0)
        self.update_controls()
        self.controller.start(convert_worker, str(self.context.root), requests, str(self.work), str(folder))

    def on_event(self, kind, values):
        path = values.get("path")
        if path not in self.entries:
            return
        item = self.entries[path]
        if kind == "started":
            item.setText(1, tr('Обработка…'))
        elif kind == "saved":
            self.saved += 1
            item.setText(1, tr('Готово'))
            item.setToolTip(1, str(values["result"]))
        elif kind == "file_failed":
            self.failed += 1
            item.setText(1, tr('Ошибка'))
            item.setToolTip(1, values["error"])
            self.status.setText(values["error"])
        if kind in {"saved", "file_failed"}:
            self.pending.discard(path)
            self.progress.setValue(self.saved + self.failed)

    def on_finished(self, kind, values):
        for path in self.pending:
            self.entries[path].setText(1, tr('Отменено') if kind == "cancelled" else tr('Ошибка'))
        self.pending.clear()
        if kind == "failed":
            self.status.setText(values.get("error", tr('Ошибка обработки.')))
        elif kind == "cancelled":
            self.status.setText(tr('Отменено'))
        else:
            self.status.setText(tr('Готово {0} · Ошибки {1}', self.saved, self.failed))
        self.cleanup()
        self.update_controls()

    def cleanup(self):
        if self.work is not None:
            shutil.rmtree(self.work, ignore_errors=True)
            self.work = None

    def shutdown(self):
        self.controller.shutdown()
        self.cleanup()

    def dragEnterEvent(self, event):
        if self.work is None and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.add_files([url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()])
        event.acceptProposedAction()
