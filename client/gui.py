"""Настольный чат с учебной или локальной рабочей папкой."""

import argparse
import os
import re
import sys
from itertools import count
from pathlib import Path
from threading import Thread
from uuid import UUID, uuid4

import httpx2
from PySide6.QtCore import QEvent, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QKeySequence,
    QShortcut,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMainWindow,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from client import api, formulas
from client.appearance import DiffHighlight, apply_theme
from client.history import History
from client.remote import RemoteWorkdir
from client.workdir import Workdir


def error_message(error):
    if isinstance(error, httpx2.HTTPStatusError):
        code = error.response.status_code
        if code == 503:
            try:
                detail = error.response.json().get("error", {}).get("code")
            except ValueError:
                detail = None
            if detail == "workdir_image_missing":
                return "Образ рабочей папки не установлен. Запустите make up из репозитория."
            if detail == "workdir_unavailable":
                return "Сервер не смог подключиться к выбранной папке."
        if code in (401, 403):
            return "Сервер отклонил токен клиента."
        return f"Сервер вернул HTTP {code}. Проверьте состояние сессии."
    if isinstance(error, httpx2.HTTPError):
        return "Нет связи с сервером. Проверьте адрес и запуск Compose."
    return "Некорректный ответ сервера. Подробности — в серверном журнале."


class Job(QThread):
    succeeded = Signal(object)
    failed = Signal(object)

    def __init__(self, action, parent):
        super().__init__(parent)
        self.action = action

    def run(self):
        try:
            self.succeeded.emit(self.action())
        except Exception as error:
            self.failed.emit(error)


class Stream(QThread):
    received = Signal(object)
    failed = Signal(str)
    reconnecting = Signal()

    def __init__(self, client, run, parent):
        super().__init__(parent)
        self.client, self.run_id = client, run

    def run(self):
        after = 0
        for attempt in range(3):
            try:
                for event in api.events(
                    self.client, self.run_id, after, self.isInterruptionRequested
                ):
                    if event["sequence"] <= after:
                        continue
                    after = event["sequence"]
                    self.received.emit(event)
                    if event["type"] == "run.result":
                        return
            except (httpx2.HTTPError, ValueError, KeyError):
                pass
            if self.isInterruptionRequested():
                return
            if attempt < 2:
                self.reconnecting.emit()
                # Повторяется только GET с последним sequence, не команда или задача.
                if self.wait_for_retry():
                    return
        self.failed.emit("Поток событий прерван. Отмените задачу или закройте чат.")

    def wait_for_retry(self):
        for _ in range(10):
            if self.isInterruptionRequested():
                return True
            self.msleep(100)
        return False


def label(text, style):
    widget = QLabel(text)
    widget.setObjectName(style)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    return widget


def panel(name="panel"):
    widget = QFrame()
    widget.setObjectName(name)
    return widget


def text_view(name, placeholder="", fixed=False):
    view = QPlainTextEdit()
    view.setObjectName(name)
    view.setPlaceholderText(placeholder)
    view.setReadOnly(True)
    view.document().setDocumentMargin(10)
    if fixed:
        view.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
    return view


def labeled_field(title, field):
    layout = QVBoxLayout()
    layout.setSpacing(4)
    caption = label(title, "fieldLabel")
    caption.setBuddy(field)
    layout.addWidget(caption)
    layout.addWidget(field)
    return layout


CARET = "▍"
DOTS = ("●", "● ●", "● ● ●")


class ChatDocument(QTextDocument):
    """Лента не загружает ресурсы: картинка из ответа модели не читает диск и не ходит в сеть."""

    def loadResource(self, _type, _name):
        return None


def markdown(text, view, colors):
    """HTML ответа модели: формулы картинками, заголовки компактнее, код на подложке."""
    source, found = formulas.protect(text)
    document = QTextDocument()
    document.setMarkdown(source)
    # Стили документа-источника не нужны: размер и шрифт лента берёт из темы окна.
    html = document.toHtml()
    html = html[html.index(">", html.index("<body")) + 1 :]
    # Картинки не показываются: без загрузки это лишь сломанная иконка.
    html = re.sub(r"<img [^>]*>", "", html)
    for old, new in (
        ("font-size:xx-large;", "font-size:13.5pt;"),
        ("font-size:x-large;", "font-size:12.5pt;"),
        ("font-size:large;", "font-size:11.5pt;"),
        ("color:#0000ff;", f"color:{colors['accent']};"),
        (
            "font-family:'monospace';",
            f"font-family:'monospace'; background-color:{colors['inset']};",
        ),
        ('<pre style="', f'<pre style="background-color:{colors["inset"]};'),
    ):
        html = html.replace(old, new)
    return formulas.restore(html, found, view, colors)


class Turn:
    """Ответ агента в ленте: рассуждения, шаги инструментов и текст — в порядке событий."""

    keys = count()

    def __init__(self):
        self.items = []
        self.streaming = None  # элемент, чей текст растёт прямо сейчас
        self.waiting = False  # агент ждёт разрешения пользователя

    def reasoning(self, call):
        """Рассуждения вызова модели: пока они идут — раскрыты."""
        for item in self.items:
            if item["kind"] == "reasoning" and item["call"] == call:
                return item
        self.items.append(
            {"kind": "reasoning", "call": call, "key": next(self.keys), "text": "", "open": True}
        )
        return self.items[-1]

    def answer(self, call, text):
        """Фрагмент текста вызова модели; с началом текста рассуждение сворачивается."""
        self.close(call)
        item = self.answer_item(call)
        item["text"] += text
        self.streaming = self.items.index(item)

    def complete(self, text):
        """Полный текст ответа заменяет накопленные фрагменты."""
        self.answer_item().update(text=text, done=True)
        self.streaming = None

    def answer_item(self, call=None):
        """Незавершённый текст ответа вызова модели; если его не было — новый элемент."""
        for item in self.items:
            if item["kind"] == "answer" and not item["done"] and call in (None, item["call"]):
                return item
        self.items.append({"kind": "answer", "call": call, "text": "", "done": False})
        return self.items[-1]

    def step(self, text):
        self.items.append({"kind": "step", "text": text})

    def close(self, call=None):
        """Свернуть рассуждения одного вызова модели или все."""
        for index, item in enumerate(self.items):
            if item["kind"] == "reasoning" and (call is None or item["call"] == call):
                item["open"] = False
                if self.streaming == index:
                    self.streaming = None

    def finish(self):
        self.close()
        self.streaming, self.waiting = None, False


class ChatWindow(QMainWindow):
    def __init__(self, url="http://127.0.0.1:8080", token=None, model_profile=None):
        super().__init__()
        self.client = None
        self.session = self.run_id = self.pending = None
        self.jobs = set()
        self.stream = None
        self.closing = False
        self.close_done = False
        self.reopen = False
        self.release_started = False
        self.last_files = {}
        self.workdir = None
        self.history = History()
        self.announced = set()
        self.ssh_host = self.ssh_control = None
        self.folder = None
        self.thread, self.turn, self.turn_start = [], None, None
        self.caret, self.dots = False, 0
        self.follow = True
        self.shown_width = 0  # ширина ленты, под которую нарисованы формулы
        self.reflow = QTimer(self)
        self.reflow.setSingleShot(True)
        self.reflow.setInterval(250)
        self.reflow.timeout.connect(self.reflow_thread)
        self.setWindowTitle("Agent Runtime")
        self.resize(1120, 780)
        self.setMinimumSize(720, 685)
        root = QWidget()
        root.setObjectName("workspace")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(22, 18, 22, 15)
        layout.setSpacing(12)

        header = QHBoxLayout()
        header.setSpacing(12)
        brand = label("AR", "brand")
        brand.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand.setFixedSize(44, 44)
        heading = QVBoxLayout()
        heading.setSpacing(2)
        heading.addWidget(label("Agent Runtime", "title"))
        heading.addWidget(label("Рабочая среда агента", "caption"))
        header.addWidget(brand)
        header.addLayout(heading, 1)
        self.mode_badge = label("Учебная сессия", "badge")
        header.addWidget(self.mode_badge)
        layout.addLayout(header)
        layout.addWidget(
            self.connection_panel(url, token or os.getenv("CLIENT_TOKEN", "local-dev-token"))
        )

        if model_profile:
            self.model_picker.setCurrentIndex(self.model_picker.findData(model_profile))

        split = QSplitter()
        split.setChildrenCollapsible(False)
        split.setHandleWidth(12)
        split.addWidget(self.conversation_panel())
        split.addWidget(self.session_panel())
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([660, 400])
        layout.addWidget(split, 1)

        self.status = label("Нет подключения", "status")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        hints = QApplication.styleHints()
        hints.colorSchemeChanged.connect(self.set_theme)
        self.set_theme(hints.colorScheme())
        self.set_busy(False)
        Thread(target=formulas.warmup, name="formulas").start()

    def connection_panel(self, url, token):
        widget = panel("connection")
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(13, 10, 13, 12)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.url = QLineEdit(url)
        self.url.setAccessibleName("Адрес сервера")
        self.token = QLineEdit(token)
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setAccessibleName("Токен клиента")
        self.connect_button = QPushButton("Подключить чат")
        self.connect_button.setProperty("primary", True)
        self.connect_button.clicked.connect(self.connect_chat)
        row.addLayout(labeled_field("Сервер", self.url), 3)
        row.addLayout(labeled_field("Токен", self.token), 2)
        self.model_picker = QComboBox()
        self.model_picker.addItem("По настройкам сервера", None)
        self.model_picker.addItem("DeepSeek Flash", "deepseek")
        self.model_picker.addItem("Qwen", "qwen")
        row.addLayout(labeled_field("Модель чата", self.model_picker), 2)
        row.addWidget(self.connect_button, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(row)
        folder_row = QHBoxLayout()
        self.folder_path = QLineEdit()
        self.folder_path.setReadOnly(True)
        self.folder_path.setPlaceholderText("Учебная папка")
        self.folder_path.setAccessibleName("Рабочая папка")
        self.folder_button = QPushButton("Выбрать папку…")
        self.folder_button.clicked.connect(self.choose_folder)
        folder_row.addWidget(self.folder_path, 1)
        folder_row.addWidget(self.folder_button)
        layout.addLayout(folder_row)
        return widget

    @Slot()
    def choose_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Рабочая папка", self.folder or "")
        if folder:
            self.set_folder(folder)

    def set_folder(self, folder):
        self.folder = folder
        self.folder_path.setText(folder)
        self.mode_badge.setText("Локальная папка")
        self.session_hint.setText("Подтверждённые правки сохраняются в выбранной папке.")
        self.file_content.setToolTip(
            "Просмотр до 128 текстовых файлов размером до 64 КиБ. "
            "Служебные и двоичные файлы скрыты."
        )

    def conversation_panel(self):
        widget = panel()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(15, 12, 15, 12)
        layout.setSpacing(8)
        layout.addWidget(label("Чат", "section"))
        self.chat = QTextBrowser()
        self.chat.setObjectName("chat")
        # Клик по ссылке только сигнализирует: переходы и браузер отключены.
        self.chat.setOpenLinks(False)
        self.chat.setOpenExternalLinks(False)
        self.chat.setAcceptRichText(False)
        self.chat.setUndoRedoEnabled(False)
        self.chat.setPlaceholderText("Подключите чат, чтобы отправить первую задачу.")
        self.chat.setDocument(ChatDocument(self.chat))
        self.chat.document().setDocumentMargin(10)
        self.chat.setMinimumHeight(72)
        self.chat.anchorClicked.connect(self.toggle_reasoning)
        self.chat.viewport().installEventFilter(self)
        layout.addWidget(self.chat, 1)
        bar = self.chat.verticalScrollBar()
        bar.valueChanged.connect(self.track_bottom)
        bar.rangeChanged.connect(self.stick_to_bottom)
        self.pulse = QTimer(self)
        self.pulse.setInterval(450)
        self.pulse.timeout.connect(self.animate)
        layout.addWidget(self.approval_panel())

        self.message = QPlainTextEdit()
        self.message.setObjectName("composer")
        self.message.setPlaceholderText("Например: прочитай note.txt и замени original на changed")
        self.message.setFixedHeight(73)
        self.message.setAccessibleName("Сообщение агенту")
        self.message.setTabChangesFocus(True)
        self.message.document().setDocumentMargin(10)
        layout.addWidget(self.message)
        actions = QHBoxLayout()
        shortcut = QKeySequence("Ctrl+Return")
        shortcut_hint = shortcut.toString(QKeySequence.SequenceFormat.NativeText)
        actions.addWidget(label(f"Отправка · {shortcut_hint}", "caption"))
        actions.addStretch()
        self.send_button, self.cancel_button = QPushButton("Отправить"), QPushButton("Отмена")
        self.send_button.setProperty("primary", True)
        self.send_button.clicked.connect(self.send)
        self.cancel_button.clicked.connect(self.cancel)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.send_button)
        layout.addLayout(actions)
        QShortcut(shortcut, self, activated=self.send)
        return widget

    def approval_panel(self):
        self.approval = panel("approval")
        layout = QVBoxLayout(self.approval)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)
        layout.addWidget(label("Нужно разрешение", "approvalTitle"))
        self.operation = QLabel()
        self.operation.setWordWrap(True)
        self.operation.setTextFormat(Qt.TextFormat.PlainText)
        self.preview = text_view("preview", fixed=True)
        self.preview.setMinimumHeight(60)
        self.preview.setMaximumHeight(108)
        self.diff = DiffHighlight(self.preview.document())
        layout.addWidget(self.operation)
        layout.addWidget(self.preview)
        decisions = QHBoxLayout()
        self.allow, self.deny = QPushButton("Разрешить"), QPushButton("Отклонить")
        self.allow.setProperty("primary", True)
        self.allow.clicked.connect(lambda: self.decide(True))
        self.deny.clicked.connect(lambda: self.decide(False))
        decisions.addStretch()
        decisions.addWidget(self.deny)
        decisions.addWidget(self.allow)
        layout.addLayout(decisions)
        self.approval.hide()
        return self.approval

    def session_panel(self):
        widget = panel()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(13, 12, 13, 12)
        layout.setSpacing(8)
        layout.addWidget(label("Сессия", "section"))
        self.session_hint = label("Учебные файлы удаляются при закрытии чата.", "caption")
        self.session_hint.setWordWrap(True)
        layout.addWidget(self.session_hint)
        self.activity = text_view("activity", "Здесь появятся действия агента.")
        self.activity.setMaximumBlockCount(2000)
        self.file_content = text_view("fileContent", "Выберите файл.", fixed=True)
        self.file_list = QListWidget()
        self.file_list.setAccessibleName("Файлы сессии")
        self.file_list.currentTextChanged.connect(self.show_file)
        files = QSplitter(Qt.Orientation.Vertical)
        files.setChildrenCollapsible(False)
        files.addWidget(self.file_list)
        files.addWidget(self.file_content)
        files.setSizes([96, 360])
        file_panel = QWidget()
        file_layout = QVBoxLayout(file_panel)
        file_layout.setContentsMargins(0, 0, 0, 0)
        file_layout.addWidget(files, 1)
        self.refresh_files = QPushButton("Обновить файлы")
        self.refresh_files.clicked.connect(self.collect_files)
        self.refresh_files.hide()
        file_layout.addWidget(self.refresh_files, 0, Qt.AlignmentFlag.AlignRight)
        tabs = QTabWidget()
        tabs.addTab(self.activity, "Действия")
        tabs.addTab(file_panel, "Файлы")
        layout.addWidget(tabs, 1)
        self.save_history_button = QPushButton("Сохранить историю…")
        self.save_history_button.clicked.connect(self.export_history)
        layout.addWidget(self.save_history_button, 0, Qt.AlignmentFlag.AlignLeft)
        return widget

    @Slot(Qt.ColorScheme)
    def set_theme(self, scheme):
        self.diff.colors = self.colors = apply_theme(
            self,
            scheme,
            (self.url, self.token, self.chat, self.activity, self.file_content, self.message),
        )
        self.diff.rehighlight()
        self.show_thread()

    def ink(self, color, bold=False):
        fmt = QTextCharFormat()
        fmt.setForeground(QColor(self.colors[color]))
        if bold:
            fmt.setFontWeight(QFont.Weight.Bold)
        return fmt

    @Slot(int)
    def track_bottom(self, value):
        bar = self.chat.verticalScrollBar()
        self.follow = bar.maximum() - value <= self.chat.fontMetrics().height()

    def stick_to_bottom(self, *_):
        """Лента уезжает вниз, только пока пользователь смотрит в её конец."""
        bar = self.chat.verticalScrollBar()
        if self.follow:
            bar.setValue(bar.maximum())

    def tail(self):
        """Пустой блок в конце ленты."""
        cursor = QTextCursor(self.chat.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if cursor.position():
            cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
        return cursor

    def append_message(self, author, message):
        self.thread.append((author, message))
        self.write(self.tail(), (author, message))
        self.stick_to_bottom()

    def write(self, cursor, entry):
        """Элемент ленты с блока под курсором: строка автора, затем текст."""
        agent = isinstance(entry, Turn)
        if agent and entry is self.turn:
            self.turn_start = cursor.position()
        block = QTextBlockFormat()
        block.setTopMargin(12)
        block.setBottomMargin(5)
        block.setBackground(QColor(self.colors["agent_tint" if agent else "tint"]))
        cursor.setBlockFormat(block)
        name = "Агент" if agent else entry[0]
        cursor.insertText(name, self.ink("agent" if agent else "accent", bold=True))
        cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
        if agent:
            self.write_turn(cursor, entry)
        else:
            cursor.insertText(entry[1], QTextCharFormat())

    def write_turn(self, cursor, turn):
        """Рассуждения, шаги и текст ответа; курсор стоит в пустом блоке под именем агента."""
        muted = self.ink("muted")
        first = True

        def place(fmt):
            """Первый элемент занимает уже созданный пустой блок, остальные добавляют свой."""
            nonlocal first
            if first:
                first = False
                cursor.setBlockFormat(fmt)
                cursor.setCharFormat(QTextCharFormat())
            else:
                cursor.insertBlock(fmt, QTextCharFormat())

        for item in turn.items:
            fmt = QTextBlockFormat()
            fmt.setBottomMargin(4)
            if item["kind"] == "answer":
                place(fmt)
                cursor.insertHtml(markdown(item["text"], self.chat, self.colors))
                continue
            fmt.setTopMargin(2)
            place(fmt)
            if item["kind"] == "step":
                cursor.insertText(item["text"], muted)
                continue
            link = QTextCharFormat(muted)
            link.setAnchor(True)
            link.setAnchorHref("reasoning:" + str(item["key"]))
            cursor.insertText(("▾ " if item["open"] else "▸ ") + "Размышления", link)
            if item["open"]:
                fmt = QTextBlockFormat()
                fmt.setLeftMargin(14)
                place(fmt)
                cursor.insertText(item["text"], muted)
        if turn.streaming is not None:
            if self.caret:
                cursor.insertText(CARET, self.ink("accent"))
        elif self.run_id and not turn.waiting:
            place(QTextBlockFormat())
            cursor.insertText(DOTS[self.dots], muted)

    def show_turn(self):
        """Новый ответ агента дописывается в конец ленты, идущий — перерисовывается целиком."""
        cursor = QTextCursor(self.chat.document())
        if self.turn_start is None:
            self.write(self.tail(), self.turn)
        else:
            cursor.setPosition(self.turn_start)
            cursor.movePosition(QTextCursor.MoveOperation.End, QTextCursor.MoveMode.KeepAnchor)
            cursor.beginEditBlock()
            cursor.removeSelectedText()
            self.write(cursor, self.turn)
            cursor.endEditBlock()
        self.stick_to_bottom()

    def show_thread(self):
        """Вся лента из сохранённых сообщений: смена темы красит и прошлые ответы."""
        bar = self.chat.verticalScrollBar()
        value, follow = bar.value(), self.follow
        cursor = QTextCursor(self.chat.document())
        bar.blockSignals(True)
        cursor.beginEditBlock()
        cursor.select(QTextCursor.SelectionType.Document)
        cursor.removeSelectedText()
        for entry in self.thread:
            if cursor.position():
                cursor.insertBlock(QTextBlockFormat(), QTextCharFormat())
            self.write(cursor, entry)
        cursor.endEditBlock()
        self.follow = follow
        bar.blockSignals(False)
        bar.setValue(bar.maximum() if follow else value)
        self.shown_width = self.chat.viewport().width()

    def eventFilter(self, watched, event):
        """Лента изменила ширину — окно, разделитель, полоса прокрутки: формулы перерисовать."""
        if watched is self.chat.viewport() and event.type() == QEvent.Type.Resize:
            self.reflow.start()
        return super().eventFilter(watched, event)

    @Slot()
    def reflow_thread(self):
        if self.thread and self.chat.viewport().width() != self.shown_width:
            self.show_thread()

    @Slot(QUrl)
    def toggle_reasoning(self, url):
        """Клик по строке «Размышления»; ссылки из ответа модели ничего не открывают."""
        key = url.toString().removeprefix("reasoning:")
        if not key.isdigit():
            return
        for entry in self.thread:
            if not isinstance(entry, Turn):
                continue
            for item in entry.items:
                if item["kind"] == "reasoning" and item["key"] == int(key):
                    item["open"] = not item["open"]
                    if entry is self.turn:
                        self.show_turn()
                    else:
                        self.show_thread()
                    return

    @Slot()
    def animate(self):
        """Каретка мигает в конце растущего текста; когда текста нет — бегут точки."""
        if self.turn.waiting:
            return
        cursor = QTextCursor(self.chat.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if self.turn.streaming is None:
            self.dots = (self.dots + 1) % len(DOTS)
            cursor.movePosition(
                QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor
            )
            cursor.insertText(DOTS[self.dots], self.ink("muted"))
            return
        self.caret = not self.caret
        end = cursor.position()
        cursor.movePosition(
            QTextCursor.MoveOperation.PreviousCharacter, QTextCursor.MoveMode.KeepAnchor
        )
        if cursor.selectedText() == CARET:
            cursor.removeSelectedText()
        else:
            cursor.setPosition(end)
            cursor.insertText(CARET, self.ink("accent"))

    def job(self, action, success, failure=None):
        worker = Job(action, self)
        self.jobs.add(worker)
        worker.succeeded.connect(success)
        worker.failed.connect(failure or self.show_error)
        worker.finished.connect(self.job_finished)
        worker.start()

    @Slot()
    def job_finished(self):
        worker = self.sender()
        self.jobs.discard(worker)
        worker.deleteLater()
        self.finish_close()

    @Slot(object)
    def show_error(self, message):
        if not isinstance(message, str):
            message = error_message(message)
        self.status.setText(message)
        self.log(message)

    def log(self, text):
        """Строка журнала действий — на экран и в историю сессии."""
        self.activity.appendPlainText(text)
        self.history.add("activity", text=text)

    def step(self, text):
        """Действие агента: строка журнала и приглушённая строка в ответе агента."""
        self.log(text)
        if self.run_id and self.turn is not None:
            self.turn.step(text)
            self.show_turn()

    def set_busy(self, busy):
        self.busy = busy
        self.send_button.setEnabled(
            bool(self.session) and not busy and not self.stream and not self.closing
        )
        self.cancel_button.setEnabled(bool(self.run_id) and not self.closing)
        self.refresh_files.setEnabled(self.send_button.isEnabled())
        self.save_history_button.setEnabled(bool(self.session))
        if self.session:
            self.connect_button.setEnabled(self.send_button.isEnabled())

    @Slot()
    def connect_chat(self):
        if self.client or self.closing:
            return
        url = self.url.text().strip()
        try:
            parsed = httpx2.URL(url)
        except httpx2.InvalidURL:
            self.show_error("Некорректный адрес сервера.")
            return
        if parsed.scheme not in ("http", "https") or not parsed.host or parsed.userinfo:
            self.show_error("Укажите HTTP/HTTPS-адрес без логина и пароля в URL.")
            return
        kind, payload = "session.fixture", {"files": {"note.txt": "original"}}
        if self.folder:
            if parsed.host not in ("localhost", "127.0.0.1", "::1"):
                self.show_error("Выбранная папка подключается к локальному Docker-серверу.")
                return
            try:
                if not self.ssh_host:
                    self.workdir = Workdir(self.folder)
            except OSError as error:
                self.show_error(f"Не удалось открыть папку: {error}")
                return
            kind = "session.create"
            if self.workdir:
                payload = {"port": self.workdir.server_port, "export_token": self.workdir.token}
            else:
                payload = {}
        try:
            self.client = api.connect(url, self.token.text())
        except (ValueError, UnicodeError):
            self.close_workdir()
            self.show_error("Проверьте токен клиента: он должен содержать символы ASCII.")
            return
        if profile := self.model_picker.currentData():
            payload["model_profile"] = profile
        self.model_picker.setEnabled(False)
        self.session = str(uuid4())
        self.url.setEnabled(False)
        self.token.setEnabled(False)
        self.connect_button.setEnabled(False)
        self.folder_button.setEnabled(False)
        self.status.setText(
            "Подключаем рабочую папку…" if self.workdir else "Создаём учебную сессию…"
        )

        def provision():
            if self.folder and self.ssh_host:
                self.workdir = RemoteWorkdir(
                    self.folder, UUID(self.session), self.ssh_host, self.ssh_control
                )
                payload.update(port=self.workdir.server_port, export_token=self.workdir.token)
            return api.post(self.client, "/v0/sessions", kind, session_id=self.session, **payload)

        self.job(provision, self.connected, self.connection_failed)

    def close_workdir(self):
        if self.workdir:
            self.workdir.close()
            self.workdir = None

    @Slot(object)
    def connection_failed(self, error):
        self.close_workdir()
        if isinstance(error, httpx2.HTTPStatusError) and error.response.status_code in (401, 403):
            # Отказ авторизации однозначен: сессия не создавалась.
            self.client.close()
            self.client = self.session = None
            self.url.setEnabled(True)
            self.token.setEnabled(True)
            self.model_picker.setEnabled(True)
            self.connect_button.setEnabled(True)
            self.folder_button.setEnabled(True)
            self.show_error(error)
        else:
            # После неоднозначного POST сохраняем UUID для закрытия сессии.
            self.show_error(error_message(error) + " Закройте окно и подключитесь заново.")

    @Slot(object)
    def connected(self, _):
        if self.closing:
            return
        self.status.setText(
            "Рабочая папка подключена" if self.workdir else "Готов к задаче · учебная сессия"
        )
        self.refresh_files.setVisible(bool(self.workdir))
        self.connect_button.setText("Новый чат")
        self.connect_button.clicked.disconnect(self.connect_chat)
        self.connect_button.clicked.connect(self.new_chat)
        self.history.start(
            self.url.text(),
            self.model_picker.currentData(),
            Path(self.folder).name if self.folder else None,
        )
        if self.history.directory:
            self.log("История чата: " + str(self.history.directory))
        else:
            self.log("История чата не сохраняется: " + str(self.history.error))
        self.set_busy(False)
        self.collect_files()
        self.message.setFocus()

    @Slot()
    def send(self):
        message = self.message.toPlainText().strip()
        if not self.send_button.isEnabled() or not message:
            return
        self.run_id = str(uuid4())
        # Отправка возвращает ленту вниз, даже если пользователь листал вверх.
        self.follow = True
        self.append_message("Вы", message)
        self.history.add("user", text=message)
        self.announced.clear()
        self.message.clear()
        self.turn, self.turn_start = Turn(), None
        self.caret, self.dots = False, 0
        self.thread.append(self.turn)
        self.show_turn()
        self.pulse.start()
        self.set_busy(True)
        self.cancel_button.setEnabled(False)
        self.status.setText("Передаём задачу…")
        self.job(
            lambda: api.post(
                self.client,
                "/v0/tasks",
                "task",
                session_id=self.session,
                run_id=self.run_id,
                message=message,
            ),
            self.task_started,
            self.task_uncertain,
        )

    @Slot(object)
    def task_uncertain(self, error):
        self.show_error(
            error_message(error) + " Проверяем известный запуск; повторно задачу не отправляем."
        )
        self.task_started(None)

    @Slot(object)
    def task_started(self, _):
        if self.closing:
            return
        self.status.setText("Агент работает…")
        self.cancel_button.setEnabled(True)
        self.stream = Stream(self.client, self.run_id, self)
        self.stream.received.connect(self.on_event)
        self.stream.failed.connect(self.show_error)
        self.stream.reconnecting.connect(self.reconnecting)
        self.stream.finished.connect(self.stream_finished)
        self.stream.start()

    @Slot()
    def reconnecting(self):
        self.status.setText("Восстанавливаем поток событий…")

    @Slot()
    def stream_finished(self):
        self.sender().deleteLater()
        self.stream = None
        if self.run_id:
            # Поток кончился без итога задачи: индикатор остаётся, но уже не мигает.
            self.pulse.stop()
            self.caret = False
            self.show_turn()
        self.set_busy(self.busy)
        self.finish_close()

    @Slot(object)
    def on_event(self, event):
        if self.closing or event.get("run_id", self.run_id) != self.run_id:
            return
        if event["type"] == "run.result":
            if not self.run_id:
                return
            result = event["result"]
            labels = {
                "ok": "Задача завершена",
                "error": "Задача завершилась с ошибкой",
                "cancelled": "Задача отменена; завершённые правки сохранены",
            }
            self.status.setText(labels.get(result["status"], "Задача завершена"))
            code = (result.get("error") or {}).get("code")
            if result["status"] == "cancelled":
                self.step("Задача отменена")
            elif code:
                self.step(
                    "Для выбранной модели на сервере не задан API-ключ."
                    if code == "api_key_missing"
                    else "Ошибка: " + code
                )
            self.turn.finish()
            self.pulse.stop()
            self.caret = False
            self.history.finished(result)
            self.run_id = self.pending = None
            self.show_turn()
            self.approval.hide()
            self.cancel_button.setEnabled(False)
            self.collect_files()
            return
        data = event["data"]
        kind = event["event"]
        if kind == "model_delta":
            if data["channel"] == "reasoning_content":
                self.history.reasoning += data["text"]
                item = self.turn.reasoning(data["model_call"])
                item["text"] += data["text"]
                self.turn.streaming = self.turn.items.index(item)
            elif data["channel"] == "content":
                self.history.answer += data["text"]
                self.turn.answer(data["model_call"], data["text"])
            else:
                return
            self.show_turn()
        elif kind == "message":
            self.history.assistant(data["text"])
            self.turn.complete(data["text"])
            self.show_turn()
        elif kind == "approval_required":
            self.pending = data["operation_id"]
            operation = data["operation"]
            writing = operation["kind"] == "WriteFile"
            self.history.add("approval", operation=operation, diff=data.get("diff"))
            # Команда видна только в запросе на разрешение: в событии инструмента её нет.
            requested = (
                f"Запись файла: {operation['path']}"
                if writing
                else f"Команда: {operation['command']}"
            )
            self.turn.waiting = True
            self.step(requested + " — ждёт разрешения")
            self.operation.setText(
                "Запись файла: " + operation["path"]
                if writing
                else "Выполнение команды в сандбоксе"
            )
            self.diff.enabled = "diff" in data
            self.preview.setPlainText(data.get("diff", operation.get("command", "")))
            self.allow.setEnabled(True)
            self.deny.setEnabled(True)
            self.approval.show()
            self.status.setText("Агент ждёт вашего разрешения")
        elif kind == "tool":
            phase, identifier = data.get("phase"), data["operation_id"]
            if phase in ("stdout", "stderr"):
                self.log(data["text"].rstrip())
            elif phase == "requested":
                # Команда приходит со следующим событием — запросом на разрешение.
                self.announced.add(identifier)
                if data["kind"] != "RunCommand":
                    name = {"ReadFile": "Чтение файла", "WriteFile": "Запись файла"}.get(
                        data["kind"], data["kind"]
                    )
                    self.step(name + (": " + data["path"] if data.get("path") else ""))
            elif phase == "executed":
                outcome = f"{data['status']} · {data['duration_s']:.2f} с"
                if data.get("exit_code") is not None:
                    outcome += f" · exit {data['exit_code']}"
                # Чтение без события requested — прежняя версия файла, взятая для diff.
                pre_read = data["kind"] == "ReadFile" and data.get("path")
                if pre_read and identifier not in self.announced:
                    self.step(f"Чтение файла: {data['path']} · для diff · {outcome}")
                else:
                    self.step("Результат: " + outcome)
        elif kind == "status" and data.get("phase") == "model_reply":
            self.history.model = data.get("model")
            self.history.reasoned(data["model_call"])
            self.log(
                f"Ответ модели #{data['model_call']} · {data.get('model') or 'модель не указана'}"
                f" · {data['duration_s']:.2f} с"
            )
            self.turn.close(data["model_call"])
            self.turn.streaming = None
            self.show_turn()

    @Slot()
    def collect_files(self):
        def collect():
            response = self.client.get(f"/v0/sessions/{self.session}/files")
            response.raise_for_status()
            return response.json()["files"]

        self.set_busy(True)
        self.job(collect, self.files_received, self.files_failed)

    @Slot(object)
    def files_received(self, files):
        if self.closing:
            return
        self.last_files = files
        self.file_list.clear()
        self.file_content.clear()
        self.file_list.addItems(sorted(files))
        self.file_list.setCurrentRow(0)
        self.set_busy(False)

    @Slot(object)
    def files_failed(self, message):
        self.show_error(message)
        self.set_busy(False)

    @Slot(str)
    def show_file(self, name):
        self.file_content.setPlainText(self.last_files.get(name, {}).get("content", ""))

    def decide(self, approved):
        if not self.pending or not self.allow.isEnabled():
            return
        operation = self.pending
        self.allow.setEnabled(False)
        self.deny.setEnabled(False)
        # Решение фиксируется в момент нажатия: ответ на POST может прийти позже событий задачи.
        self.history.add("decision", approved=approved, operation_id=operation)
        decision = "Разрешено" if approved else "Отклонено"
        self.activity.appendPlainText(decision)
        self.turn.waiting = False
        self.turn.step(decision)
        self.show_turn()
        self.job(
            lambda: api.post(
                self.client,
                "/v0/approvals",
                "approval",
                session_id=self.session,
                run_id=self.run_id,
                operation_id=operation,
                approved=approved,
            ),
            lambda _: self.decided(operation),
            lambda error: self.approval_failed(operation, error),
        )

    def decided(self, operation):
        if self.pending == operation:
            self.pending = None
            self.approval.hide()
            self.status.setText("Агент работает…")

    def approval_failed(self, operation, message):
        self.show_error(message)
        if self.pending == operation:
            # Повтор того же approval идемпотентен; решение можно отправить снова.
            self.allow.setEnabled(True)
            self.deny.setEnabled(True)

    @Slot()
    def export_history(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить историю", "history.md", "Markdown (*.md)"
        )
        if path:
            try:
                self.history.export(path)
            except OSError as error:
                self.show_error(f"Не удалось сохранить историю: {error}")

    @Slot()
    def cancel(self):
        if not self.run_id:
            return
        run = self.run_id
        self.cancel_button.setEnabled(False)
        self.status.setText("Останавливаем задачу…")
        self.job(
            lambda: api.post(
                self.client, "/v0/cancel", "run.cancel", session_id=self.session, run_id=run
            ),
            lambda state: self.cancel_received(run, state),
            self.cancel_failed,
        )

    def cancel_received(self, run, state):
        if state.get("state") == "finished" and self.run_id == run:
            self.on_event({"type": "run.result", "run_id": run, "result": state["result"]})

    @Slot(object)
    def cancel_failed(self, message):
        self.show_error(message)
        self.cancel_button.setEnabled(bool(self.run_id) and not self.closing)

    @Slot()
    def new_chat(self):
        self.reopen = True
        self.close()

    def closeEvent(self, event):
        if self.close_done or not self.client:
            self.history.save()
            event.accept()
            return
        event.ignore()
        if self.closing:
            return
        self.closing = True
        self.set_busy(True)
        self.approval.setEnabled(False)
        self.status.setText("Закрываем сессию…")
        if self.stream:
            self.stream.requestInterruption()
        # Сначала завершаем текущие POST, затем закрываем созданную ими сессию.
        self.finish_close()

    def finish_close(self):
        if not self.closing or self.jobs:
            return
        if not self.client:
            self.close_done = True
            QTimer.singleShot(0, self.close)
            return
        if self.release_started:
            if self.stream:
                return
            if self.workdir:
                self.job(self.close_workdir, lambda _: None)
                return
            self.close_done = True
            self.client.close()
            QTimer.singleShot(0, self.close)
            return
        self.release_started = True
        self.job(
            lambda: api.close_session(self.client, self.session),
            lambda _: None,
            self.close_failed,
        )

    @Slot(object)
    def close_failed(self, error):
        self.reopen = False
        self.closing = False
        self.release_started = False
        self.set_busy(True)
        self.show_error(
            error_message(error) + " Закрытие сессии не подтверждено. Закройте окно ещё раз."
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", choices=("deepseek", "qwen"))
    parser.add_argument("--ssh", help="SSH-хост с удалённым runtime")
    parser.add_argument("--ssh-control", help="Сокет открытого SSH-соединения")
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--smoke-test", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Agent Runtime")
    url, token, profile, folder = args.url, None, args.model, None
    while True:
        window = ChatWindow(url, token, profile)
        window.ssh_host, window.ssh_control = args.ssh, args.ssh_control
        if folder:
            window.set_folder(folder)
        window.show()
        if args.smoke_test:
            QTimer.singleShot(200, window.close)
        result = app.exec()
        if not window.reopen:
            return result
        url, token = window.url.text(), window.token.text()
        profile, folder = window.model_picker.currentData(), window.folder
        window.deleteLater()


if __name__ == "__main__":
    raise SystemExit(main())
