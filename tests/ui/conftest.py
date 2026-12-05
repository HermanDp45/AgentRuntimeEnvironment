"""Общие настройки UI-тестов: история сессий пишется во временную папку, не в домашний каталог."""

import pytest


@pytest.fixture(autouse=True)
def history_dir(tmp_path_factory, monkeypatch):
    # Отдельная папка: tmp_path в некоторых тестах становится рабочей папкой агента.
    monkeypatch.setenv("ARE_HISTORY_DIR", str(tmp_path_factory.mktemp("history")))
