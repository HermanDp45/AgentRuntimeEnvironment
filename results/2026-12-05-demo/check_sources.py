"""Сверка исходников в контейнерах и образе стека с деревом ревизии по SHA-256.

    PYTHONPATH=. uv run --frozen --offline python results/2026-12-05-demo/check_sources.py \\
        4e915c2 are-checkpoint

Нужны открытый SSH ControlMaster (ARE_BAF_HOST, ARE_BAF_CONTROL) и репозиторий с ревизией.
Для каждого контейнера перечисляются файлы в каталогах, куда Dockerfile копирует исходники;
хеш каждого сравнивается с файлом ревизии (git archive). Образ сандбокса запускается без сети.
Код выхода 1, если в контейнере есть файл с другим хешем или без соответствия в ревизии.
"""

import hashlib
import io
import os
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Репозиторий → контейнер: каталоги с префиксом, отдельные файлы по имени.
LAYOUT = {
    "{p}-gateway-1": {"services/gateway/src": "src"},
    "{p}-harness-1": {
        "services/harness/src": "src",
        "contracts": "contracts",
        "services/harness/config.toml": "config.toml",
    },
    "{p}-sandbox-manager-1": {
        "services/sandbox-manager/src": "src",
        "contracts": "contracts",
        "services/sandbox-manager/config.toml": "config.toml",
    },
    "{p}-llm-proxy-1": {
        "services/llm-proxy/src": "src",
        "services/llm-proxy/testing": "test",
        "contracts/models.py": "src/contracts/models.py",
    },
}
IMAGE = "{p}-sandbox:v0"
IMAGE_LAYOUT = {
    "contracts/__init__.py": "opt/contracts/__init__.py",
    "contracts/paths.py": "opt/contracts/paths.py",
    "services/sandbox-manager/sandbox/sandbox_worker.py": "opt/sandbox_worker.py",
}


def remote(*args):
    """Команда на сервере; аргументы экранируются, ssh передаёт ему одну строку."""
    command = [
        "ssh",
        "-S",
        os.environ["ARE_BAF_CONTROL"],
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
        "--",
        os.environ["ARE_BAF_HOST"],
        shlex.join(args),
    ]
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=120).stdout


def revision_files(revision):
    """Путь → SHA-256 для файлов ревизии: рабочее дерево и индекс не читаются."""
    archive = subprocess.run(
        ["git", "archive", revision], cwd=ROOT, check=True, capture_output=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return {
            member.name: hashlib.sha256(tar.extractfile(member).read()).hexdigest()
            for member in tar.getmembers()
            if member.isfile()
        }


def digests(*args):
    """Путь → SHA-256 для файлов, перечисленных sha256sum на сервере."""
    output = remote(*args)
    return {line.split(maxsplit=1)[1]: line.split(maxsplit=1)[0] for line in output.splitlines()}


def source_path(name, layout):
    # Точные соответствия раньше префиксных: файл внутри каталога важнее самого каталога.
    for repo, container in layout.items():
        if name == container:
            return repo
    for repo, container in layout.items():
        if name.startswith(container + "/"):
            return repo + name[len(container) :]
    return None


def compare(label, found, layout, expected):
    matched, problems = 0, []
    for name, digest in sorted(found.items()):
        repo = source_path(name, layout)
        if repo is None:
            problems.append(f"{name}: нет соответствия в ревизии")
        elif expected.get(repo) != digest:
            problems.append(f"{name}: хеш отличается от {repo}")
        else:
            matched += 1
    print(f"{'ok' if not problems else 'FAILED':6} {label:38} совпало {matched}")
    for problem in problems:
        print("       ", problem)
    return matched, len(problems)


def main(revision, project):
    expected = revision_files(revision)
    total, problems = 0, 0
    for template, layout in LAYOUT.items():
        container = template.format(p=project)
        targets = " ".join(sorted(set(layout.values())))
        found = digests(
            "docker",
            "exec",
            container,
            "sh",
            "-c",
            f"cd /app && find {targets} -type f | xargs sha256sum",
        )
        matched, failed = compare(container, found, layout, expected)
        total, problems = total + matched, problems + failed
    found = digests(
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--entrypoint",
        "sh",
        IMAGE.format(p=project),
        "-c",
        "cd / && find opt -type f | xargs sha256sum",
    )
    matched, failed = compare(IMAGE.format(p=project), found, IMAGE_LAYOUT, expected)
    print(f"Ревизия {revision}: совпало {total + matched}, проблем {problems + failed}.")
    return 1 if problems + failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1], sys.argv[2]))
