"""Формулы ответа модели: LaTeX → картинки matplotlib mathtext.

Qt показывает Markdown, но не математику. Формулы вырезаются из текста до разбора Markdown —
иначе парсер съест обратные слэши, — и вставляются картинками в готовый HTML. Формулу, которую
mathtext не понимает, показываем исходником моноширинным текстом.
"""

import hashlib
import html
import logging
import os
import re
import sys
import threading
import warnings
from functools import lru_cache
from pathlib import Path

SCALE = 2  # картинка вдвое крупнее экранного размера: чётко на Retina
LOCK = threading.Lock()  # прогрев идёт в фоне, а matplotlib не потокобезопасен
BACKEND = None  # Figure, FigureCanvasAgg, numpy — подгружаются при первой формуле
WARMED = threading.Event()  # прогрев запускается один раз на процесс

# Блоки и строки кода пропускаются: $HOME в команде — не формула. Одиночный $ — как в KaTeX:
# после открывающего и перед закрывающим нет пробела, за закрывающим не идёт цифра.
MATH = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,})[^\n]*\n.*?^[ \t]*(?P=fence)[`~]*[ \t]*$"
    r"|(?P<code>`+)[^\n]*?(?P=code)"
    r"|\$\$(?P<d2>.+?)\$\$"
    r"|\\\[(?P<d1>.+?)\\\]"
    r"|\\\((?P<i1>.+?)\\\)"
    r"|(?<![\\$\w])\$(?![\s$])(?P<i2>[^$\n]+?)(?<![\s\\])\$(?!\d)",
    re.S | re.M,
)
ENVIRONMENT = re.compile(r"\\begin\{(?P<env>[A-Za-z*]+)\}(?P<body>.*?)\\end\{(?P=env)\}", re.S)
MULTILINE = {"aligned", "alignedat", "align", "gather", "gathered", "split", "eqnarray"}
ALIASES = {
    "le": r"\leq",
    "ge": r"\geq",
    "gets": r"\leftarrow",
    "implies": r"\Rightarrow",
    "iff": r"\Leftrightarrow",
    "tfrac": r"\frac",
    "dfrac": r"\frac",
    "textrm": r"\text",
    "textbf": r"\mathbf",
    "lvert": "|",
    "rvert": "|",
    "bmod": r"\mod",
    "hphantom": r"\phantom",
    "vphantom": r"\phantom",
    "medspace": r"\;",
    "space": r"\ ",
    "textdegree": "°",
    "#": "#",
    "&": "&",
}
ALIASES.update(
    dict.fromkeys(
        (
            "displaystyle",
            "textstyle",
            "scriptstyle",
            "scriptscriptstyle",
            "limits",
            "nolimits",
            "big",
            "Big",
            "bigg",
            "Bigg",
            "bigl",
            "Bigl",
            "biggl",
            "Biggl",
            "bigr",
            "Bigr",
            "biggr",
            "Biggr",
        ),
        "",
    )
)
SUBSTITUTE = re.compile(
    r"\\(" + "|".join(sorted(map(re.escape, ALIASES), key=len, reverse=True)) + r")(?![A-Za-z])"
)
PARAGRAPH = r"(?P<open><(?:p|li)[^>]*>)(?:<span[^>]*>)*\s*{}\s*(?:</span>)*</(?:p|li)>"


def backend():
    """Импорт matplotlib стоит четверть секунды, а без готового кэша шрифтов — много дольше."""
    global BACKEND
    if BACKEND is None:
        if getattr(sys, "frozen", False):
            # Сборка PyInstaller подменяет каталог настроек временным: кэш шрифтов строился бы
            # при каждом запуске (около 10 с). Берём постоянный рядом с историей чата.
            try:
                config = Path.home() / ".agent-runtime" / "matplotlib"
                config.mkdir(parents=True, exist_ok=True)
                os.environ["MPLCONFIGDIR"] = str(config)
            except OSError:
                pass  # домашний каталог не записывается — остаётся временный каталог сборки
        import matplotlib
        import numpy
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure

        matplotlib.rcParams["mathtext.fontset"] = "stixsans"
        BACKEND = Figure, FigureCanvasAgg, numpy
    return BACKEND


def unwrap(latex, command):
    """\\command{текст} → текст; скобки могут быть вложенными."""
    while match := re.search(r"\\" + command + r"\{", latex):
        end, depth = match.end(), 1
        while end < len(latex) and depth:
            depth += (latex[end] == "{") - (latex[end] == "}")
            end += 1
        if depth:
            raise ValueError("unbalanced")
        latex = latex[: match.start()] + latex[match.end() : end - 1] + latex[end:]
    return latex


def prepare(latex, display):
    """Строки формулы в терминах mathtext; None — синтаксис ему незнаком."""
    try:
        latex = unwrap(latex, "boxed")

        def flatten(match):
            if match["env"].rstrip("*") not in MULTILINE:
                raise ValueError(match["env"])
            return match["body"]

        latex = re.sub(ENVIRONMENT, flatten, latex)
    except ValueError:
        return None
    # Модели вставляют узкие неразрывные пробелы; в математике пробел между цифрами — разряд.
    latex = re.sub("[\u00a0\u2002\u2003\u2007\u2009\u202f]", " ", latex)
    latex = re.sub(
        r"\\text\{[^{}]*\}|(?<=\d) (?=\d)", lambda m: "\\," if m[0] == " " else m[0], latex
    )
    latex = SUBSTITUTE.sub(lambda m: ALIASES[m[1]], latex)
    rows = re.split(r"\\\\", latex) if display else [latex]
    return [row.replace("&", "").strip() for row in rows if row.strip()]


def protect(text):
    """Убрать формулы из текста, оставив метки: (текст, описание формул)."""
    found = []

    def cut(match):
        if match["fence"] or match["code"]:
            return match[0]
        display = match["d2"] is not None or match["d1"] is not None
        body = match["d2"] or match["d1"] or match["i1"] or match["i2"]
        found.append(
            {
                "display": display,
                "rows": prepare(body.strip(), display),
                "source": match[0].strip(),
            }
        )
        token = f"MATHIX{len(found) - 1}IX"
        if not display:
            return token
        # Формула на отдельной строке: пустые строки вокруг делают её собственным абзацем.
        before = text[text.rfind("\n", 0, match.start()) + 1 : match.start()]
        after = text[match.end() :]
        line = after if "\n" not in after else after[: after.index("\n")]
        return f"\n\n{token}\n\n" if not before.strip(" \t") and not line.strip(" \t") else token

    text = MATH.sub(cut, text)
    return re.sub(r"\n{3,}(?=MATHIX)|(?<=IX)\n{3,}", "\n\n", text), found


@lru_cache(maxsize=512)
def render(latex, color, size, middle):
    """(QImage, имя ресурса) в SCALE-кратном размере; None — нарисовать не удалось.

    Строчная формула получает прозрачные поля: Qt ставит центр картинки на середину шрифта
    ленты (middle — пикселей над базой), поля выводят базу формулы на базу текста.
    """
    from PySide6.QtGui import QImage  # без Qt модуль импортируется и в unit-тестах

    Figure, Canvas, numpy = backend()
    notices = []
    handler = logging.Handler()
    handler.emit = lambda record: notices.append(record.getMessage())
    log = logging.getLogger("matplotlib")  # «Glyph missing from font» идёт в журнал
    log.addHandler(handler)
    try:
        with LOCK, warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            dpi, margin = 96 * SCALE, 2
            source = f"${latex}$"
            figure = Figure(figsize=(1, 1), dpi=dpi)
            canvas = Canvas(figure)
            text = figure.text(0.5, 0.5, source, fontsize=size, color=color, va="baseline")
            canvas.draw()
            box = text.get_window_extent(canvas.get_renderer())
            anchor = figure.transSubfigure.transform(text.get_position())
            above, depth = box.y1 - anchor[1], anchor[1] - box.y0
            width, height = box.x1 - box.x0 + 2 * margin, above + depth + 2 * margin
            if middle is not None:
                shift = middle * SCALE - above + depth  # на сколько формула несимметрична
                height += abs(shift)
                above += max(0, shift)
            figure = Figure(figsize=(width / dpi, height / dpi), dpi=dpi)
            canvas = Canvas(figure)
            figure.patch.set_alpha(0)
            figure.text(
                margin / width,
                (height - margin - above) / height,
                source,
                fontsize=size,
                color=color,
                va="baseline",
            )
            canvas.draw()
            rgba = numpy.asarray(canvas.buffer_rgba())
    except Exception:  # noqa: BLE001 — любая ошибка отрисовки: формула останется исходником
        return None
    finally:
        log.removeHandler(handler)
    if any("missing" in str(note).lower() for note in notices + caught):
        return None
    image = QImage(bytes(rgba), rgba.shape[1], rgba.shape[0], QImage.Format.Format_RGBA8888).copy()
    key = f"{latex}|{color}|{size}|{middle}".encode()
    return image, "formula:" + hashlib.sha1(key).hexdigest()[:16]


def warmup():
    """Фоновый прогрев после открытия окна: импорт matplotlib, кэш шрифтов, первый разбор."""
    if WARMED.is_set():
        return
    WARMED.set()
    try:
        render("x", "#000000", 10.0, None)
    except Exception:  # noqa: BLE001 — прогрев не должен мешать окну
        logging.getLogger(__name__).warning("Формулы: прогрев не удался", exc_info=True)


def source(entry, colors, block):
    """Формула как код: mathtext её не понял. Отдельная становится своим абзацем."""
    style = f"font-family:'monospace'; background-color:{colors['inset']};"
    code = f'<span style="{style}">{html.escape(entry["source"])}</span>'
    if not block:
        return code
    return f'<p align="left" style="margin-top:6px; margin-bottom:6px;">{code}</p>'


def tag(document, picture, display, limit):
    """Картинка — ресурс документа; слишком широкая уменьшается до ширины ленты."""
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QTextDocument

    image, name = picture
    document.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), image)
    width, height = image.width() / SCALE, image.height() / SCALE
    if width > limit:
        height, width = height * limit / width, float(limit)
    align = "" if display else ' align="middle"'
    return f'<img src="{name}" width="{width:.0f}" height="{height:.0f}"{align} />'


def restore(markup, found, view, colors):
    """Заменить метки формул картинками; разметку без формул возвращает как есть."""

    if not found:
        return markup
    font = view.font()
    size = (font.pointSizeF() if font.pointSizeF() > 0 else font.pixelSize() * 0.75) * 1.18
    metrics = view.fontMetrics()
    middle = (metrics.ascent() - metrics.descent()) / 2
    limit = view.viewport().width() - 24
    for index, entry in enumerate(found):
        match = entry["display"] and re.search(PARAGRAPH.format(f"MATHIX{index}IX"), markup)
        pictures = []
        for row in entry["rows"] or []:
            picture = render(
                row, colors["text"], round(size, 2), None if entry["display"] else middle
            )
            if picture is None:
                pictures = []
                break
            pictures.append(picture)
        if pictures:
            body = "<br />".join(
                tag(view.document(), picture, entry["display"], limit) for picture in pictures
            )
        else:
            body = source(entry, colors, block=bool(match))
        if match:
            open_ = match["open"]
            if open_.startswith("<li"):
                open_ = f'{open_}<p align="center" style="margin-top:4px; margin-bottom:6px;">'
                body = open_ + body + "</p></li>"
            else:
                for side in ("top", "bottom"):
                    open_ = open_.replace(f"margin-{side}:0px", f"margin-{side}:6px")
                body = open_.replace("<p", '<p align="center"', 1) + body + "</p>"
            markup = markup[: match.start()] + body + markup[match.end() :]
        else:
            markup = markup.replace(f"MATHIX{index}IX", body)
    return markup
