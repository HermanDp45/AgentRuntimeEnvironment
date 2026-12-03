"""Чекер данных: эталоны вне workdir, код кандидата здесь не исполняется."""

import ast
import json
from pathlib import Path

import yaml

MISSING = object()


def describe(expected, actual):
    """Какое расхождение с эталоном покажем в причине отказа."""
    if type(actual) is not type(expected):
        return f"тип {type(actual).__name__} вместо {type(expected).__name__}"
    if isinstance(expected, dict):
        keys = sorted(
            key
            for key in expected.keys() | actual.keys()
            if expected.get(key, MISSING) != actual.get(key, MISSING)
        )
        return "поля " + ", ".join(map(str, keys))
    if isinstance(expected, list):
        if len(actual) != len(expected):
            return f"{len(actual)} элементов вместо {len(expected)}"
        return "элементы " + ", ".join(
            str(index)
            for index, (got, want) in enumerate(zip(actual, expected, strict=True))
            if got != want
        )
    return f"значение {actual!r}"


def check(task, work):
    task, work = Path(task), Path(work)
    spec = json.loads((task / "expected.json").read_text())
    editable = set(spec["outputs"])
    failures = []
    for name, rule in spec["outputs"].items():
        path = work / name
        if path.is_symlink() or not path.is_file():
            failures.append(f"{name}: файл отсутствует")
            continue
        data = path.read_bytes()
        try:
            if "ast" in rule:
                if ast.dump(ast.parse(data)) != ast.dump(ast.parse(rule["ast"])):
                    failures.append(f"{name}: код не совпадает с эталоном")
            elif "yaml" in rule:
                if json.dumps(yaml.safe_load(data), sort_keys=True) != json.dumps(
                    rule["yaml"], sort_keys=True
                ):
                    failures.append(f"{name}: содержимое не совпадает с эталоном")
            elif "json" in rule:
                actual = json.loads(data)
                if json.dumps(actual, sort_keys=True) != json.dumps(rule["json"], sort_keys=True):
                    got = json.dumps(actual, ensure_ascii=False, sort_keys=True)[:160]
                    failures.append(f"{name}: {describe(rule['json'], actual)}; фактически {got}")
            elif "lines" in rule:
                # Множество строк: порядок ответа не важен, повторы и лишние строки недопустимы.
                lines = [line.strip() for line in data.decode("utf-8").splitlines()]
                if sorted(line for line in lines if line) != sorted(rule["lines"]):
                    failures.append(f"{name}: множество строк не совпадает с эталоном")
            elif "text" in rule:
                text = data.decode(rule.get("encoding", "utf-8"))
                if rule.get("strip", False):
                    text = text.strip()
                if text != rule["text"]:
                    failures.append(f"{name}: текст не совпадает с эталоном")
            elif "contains" in rule:
                # Свободная формулировка: достаточно упоминуть заданные слова.
                text = data.decode("utf-8")
                absent = [word for word in rule["contains"] if word not in text]
                if absent:
                    failures.append(f"{name}: нет упоминаний {', '.join(absent)}")
        except (OSError, UnicodeError, ValueError, SyntaxError, yaml.YAMLError) as error:
            # Неверный YAML или JSON — отрицательный вердикт, а не сбой раннера.
            failures.append(f"{name}: не разобран ({type(error).__name__})")
    for original in (task / "fixture").rglob("*"):
        name = original.relative_to(task / "fixture").as_posix()
        target = work / name
        if original.is_file() and name not in editable:
            try:
                changed = (
                    target.is_symlink()
                    or not target.is_file()
                    or target.read_bytes() != original.read_bytes()
                )
            except OSError:
                changed = True
            if changed:
                failures.append(f"{name}: источник изменён")
    return not failures, "; ".join(failures)[:400] if failures else "ok"


def main(task, work):
    ok, reason = check(task, work)
    print(json.dumps({"pass": ok, "reason": reason}, ensure_ascii=False))
