"""`makker eval` picks single tasks with ``suite@task`` and ``file.py@task``."""

import pytest

from makker.interfaces.cli import eval as cli_eval


def test_split_target():
    assert cli_eval._split_target("canary") == ("canary", None)
    assert cli_eval._split_target("canary@canary") == ("canary", "canary")


def test_suite_without_task_gives_all_its_tasks():
    assert len(cli_eval._suite_factories("canary")) >= 1


def test_suite_task_selects_that_task():
    first = cli_eval._suite_factories("canary")[0]
    assert cli_eval._suite_factories("canary", first.__name__) == [first]


def test_multi_task_suite_selects_one():
    factories = cli_eval._suite_factories("jutuldarcy")
    if len(factories) < 2:
        pytest.skip("the jutuldarcy suite has a single task")
    assert cli_eval._suite_factories("jutuldarcy", factories[1].__name__) == [factories[1]]


def test_unknown_task_names_the_suite_tasks():
    with pytest.raises(ValueError, match="has no task nope"):
        cli_eval._check_target("canary@nope")


def test_unknown_suite():
    with pytest.raises(ValueError, match="unknown suite or path"):
        cli_eval._check_target("no_such_suite@anything")


def test_task_file_with_task_goes_to_inspect(tmp_path):
    path = tmp_path / "tasks.py"
    path.write_text("")
    target = f"{path}@anything"
    cli_eval._check_target(target)
    assert cli_eval._suite_tasks([target]) == ([], [target])
