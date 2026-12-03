"""Проба экспорта повторяется: колебание канала не останавливает сессию с папкой."""

import httpx2
import pytest

from sandbox_manager import workdir
from sandbox_manager.runtime import Rejected


class Channel:
    """Экспорт клиента, который отвечает не с первого раза."""

    def __init__(self, failures, body=b"are-workdir-v1"):
        self.failures, self.body, self.calls = failures, body, 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, path):
        self.calls += 1
        if self.calls <= self.failures:
            raise httpx2.ReadTimeout("канал", request=httpx2.Request("GET", "http://localhost/"))
        return httpx2.Response(200, content=self.body)


def mounted(failures, body=b"are-workdir-v1"):
    mount = workdir.MountedWorkdir.__new__(workdir.MountedWorkdir)
    mount.channel = Channel(failures, body)
    mount.http = lambda **_: mount.channel
    return mount


def test_export_probe_tolerates_channel_jitter(monkeypatch):
    monkeypatch.setattr(workdir.time, "sleep", lambda seconds: None)
    mount = mounted(failures=2)
    mount.check_export()  # две ошибки подряд — не приговор сессии
    assert mount.channel.calls == 3


def test_export_probe_gives_up_after_persistent_errors(monkeypatch):
    monkeypatch.setattr(workdir.time, "sleep", lambda seconds: None)
    mount = mounted(failures=10)
    with pytest.raises(Rejected):
        mount.check_export()
    assert mount.channel.calls == workdir.PROBE_ATTEMPTS


def test_export_probe_rejects_foreign_answer_immediately():
    mount = mounted(failures=0, body=b"<html>")
    with pytest.raises(Rejected):
        mount.check_export()
    assert mount.channel.calls == 1
