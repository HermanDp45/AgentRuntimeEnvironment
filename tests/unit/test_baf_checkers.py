"""Чекеры должны отклонять неверный результат и порчу исходных данных."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from baf.runner import TASKS, run_checker


def reference_outputs(task, work):
    spec = yaml.safe_load((task / "task.yaml").read_text())
    replay = json.loads(Path("services/llm-proxy/testing/baf_replay.json").read_text())
    for step in replay["\n".join(spec["messages"])]:
        if step["name"] == "write_file":
            args = step["arguments"]
            path = work / args["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(args["content"].encode(args.get("encoding", "utf-8")))


@pytest.mark.parametrize("identifier", ["B9.1", "B9.2", "B9.3"])
def test_normalization_checker_rejects_wrong_result_and_source_change(tmp_path, identifier):
    task = TASKS[identifier]
    shutil.copytree(task / "fixture", tmp_path, dirs_exist_ok=True)
    expected = json.loads((task / "expected.json").read_text())
    output = tmp_path / "result.json"
    output.write_text(json.dumps(expected))
    assert run_checker(task / "check.py", tmp_path)["pass"]
    output.write_text('{"rows": [], "errors": []}')
    assert not run_checker(task / "check.py", tmp_path)["pass"]
    output.write_text(json.dumps(expected))
    (tmp_path / "input.csv").write_text("corrupted")
    assert not run_checker(task / "check.py", tmp_path)["pass"]


@pytest.mark.parametrize("identifier", sorted(TASKS))
def test_corpus_checkers_accept_reference_and_reject_missing_output(tmp_path, identifier):
    task = TASKS[identifier]
    spec = yaml.safe_load((task / "task.yaml").read_text())
    shutil.copytree(task / "fixture", tmp_path, dirs_exist_ok=True)
    reference_outputs(task, tmp_path)
    assert run_checker(task / "check.py", tmp_path)["pass"]
    (tmp_path / spec["answer_file"]).unlink()
    assert not run_checker(task / "check.py", tmp_path)["pass"]


@pytest.mark.parametrize(
    "identifier, name, broken",
    [
        ("B3.3", "countries.yaml", "countries:\n  norway: [\n"),
        ("C4", "clean.json", '{"rows": [\n'),
        ("B1.4", "answer.txt", b"\xff\xfe\x00"),
    ],
)
def test_unparsable_output_is_negative_verdict_not_runner_error(tmp_path, identifier, name, broken):
    """Неверный YAML, JSON или кодировка в ответе агента — отказ чекера с именем файла."""
    task = TASKS[identifier]
    shutil.copytree(task / "fixture", tmp_path, dirs_exist_ok=True)
    reference_outputs(task, tmp_path)
    (tmp_path / name).write_bytes(broken if isinstance(broken, bytes) else broken.encode())
    verdict = run_checker(task / "check.py", tmp_path)
    assert verdict["pass"] is False
    assert f"{name}: не разобран" in verdict["reason"]


def test_verdict_names_files_and_values_that_differ(tmp_path):
    """C4: причина отказа различает нормализацию (clean.json) и итог (report.json)."""
    task = TASKS["C4"]
    shutil.copytree(task / "fixture", tmp_path, dirs_exist_ok=True)
    (tmp_path / "clean.json").write_text(
        json.dumps(
            [
                {"name": "A", "amount_cents": 1050},
                {"name": "B", "amount_cents": 123},
                {"name": "C", "amount_cents": 200},
            ]
        )
    )
    (tmp_path / "report.json").write_text(json.dumps({"total_cents": 1373, "rejected_rows": []}))
    verdict = run_checker(task / "check.py", tmp_path)
    assert verdict["pass"] is False
    assert "clean.json: 3 элементов вместо 2" in verdict["reason"]
    assert "report.json: поля rejected_rows, total_cents" in verdict["reason"]
    assert '"total_cents": 1373' in verdict["reason"]


def test_deleted_source_file_is_negative_verdict(tmp_path):
    task = TASKS["B1.4"]
    shutil.copytree(task / "fixture", tmp_path, dirs_exist_ok=True)
    reference_outputs(task, tmp_path)
    assert run_checker(task / "check.py", tmp_path)["pass"]
    source = next(path for path in (task / "fixture").rglob("*") if path.is_file()).relative_to(
        task / "fixture"
    )
    (tmp_path / source).unlink()
    verdict = run_checker(task / "check.py", tmp_path)
    assert verdict["pass"] is False and "источник изменён" in verdict["reason"]


def test_c3_accepts_any_readme_that_documents_the_function(tmp_path):
    """Прежде чекер требовал дословный текст, которого нет в задании: задача была непроходима."""
    task = TASKS["C3"]
    shutil.copytree(task / "fixture", tmp_path, dirs_exist_ok=True)
    reference_outputs(task, tmp_path)
    (tmp_path / "README.md").write_text(
        "# Utilities\n\n### unique(items)\nУбирает повторы, сохраняя порядок первого вхождения.\n"
    )
    assert run_checker(task / "check.py", tmp_path)["pass"]
    (tmp_path / "README.md").write_text("# Utilities\n\nНичего нет.\n")
    verdict = run_checker(task / "check.py", tmp_path)
    assert verdict["pass"] is False and "README.md: нет упоминаний unique" in verdict["reason"]


@pytest.mark.parametrize(
    "identifier, name, first",
    [
        ("B7.2", "answer.txt", ["editor", "reader"]),
        ("B5.2", "failed.txt", ["test_02", "test_07", "test_19"]),
        ("B2.2", "answer.txt", ["src/m000.py", "src/m017.py"]),
    ],
)
def test_catalog_set_checks_compare_lines_as_a_set(tmp_path, identifier, name, first):
    """Каталог обещает «множество совпадает»: порядок строк не должен решать исход."""
    task = TASKS[identifier]
    shutil.copytree(task / "fixture", tmp_path, dirs_exist_ok=True)
    expected = json.loads((task / "expected.json").read_text())["outputs"][name]["lines"]
    for answer, verdict in (
        ("\n".join(expected) + "\n", True),
        ("\n".join(reversed(expected)) + "\n", True),
        ("\n".join(expected[:-1]) + "\n", False),
        ("\n".join([*expected, expected[0]]) + "\n", False),
    ):
        (tmp_path / name).write_text(answer)
        assert run_checker(task / "check.py", tmp_path)["pass"] is verdict, (identifier, answer)
    assert expected[: len(first)] == first


def test_c4_task_names_the_output_schemas():
    """C4: модель решала задачу верно, но заворачивала список — схемы не было в условии."""
    spec = yaml.safe_load((TASKS["C4"] / "task.yaml").read_text())
    message = "\n".join(spec["messages"])
    assert "JSON-массив без обёртки" in message and '"name": имя, "amount_cents"' in message
    assert "rejected_rows" in message


def test_c3_task_names_the_test_requirement():
    """C3: скрытая проверка требует, чтобы тест агента отвергал сломанную утилиту."""
    spec = yaml.safe_load((TASKS["C3"] / "task.yaml").read_text())
    message = "\n".join(spec["messages"])
    assert "Тест должен проверять список с повторами" in message
