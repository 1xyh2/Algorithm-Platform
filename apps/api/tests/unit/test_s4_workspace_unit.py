from __future__ import annotations

import pytest

from app.core.config import Settings
from app.modules.workspace.domain import (
    MAX_FILE_BYTES,
    WorkspaceValidationError,
    build_problem_solution_filename,
    build_unique_filename,
    build_unique_folder_name,
    compute_folder_depth,
    compute_subtree_folder_height,
    get_starter_template,
    is_descendant,
    measure_content,
    resolve_file_language,
    validate_node_name,
)
from app.worker import build_default_worker_tasks


def test_extension_to_language_binding_rules() -> None:
    assert resolve_file_language("main.cpp") == "cpp20"
    assert resolve_file_language("main.cpp", "cpp17") == "cpp17"
    assert resolve_file_language("main.cpp", "cpp20") == "cpp20"
    assert resolve_file_language("main.cpp", None, current_language="cpp17") == "cpp17"
    assert resolve_file_language("solve.py") == "python3"
    assert resolve_file_language("Solution.java") == "java21"
    assert resolve_file_language("solution.go") == "go"

    with pytest.raises(WorkspaceValidationError) as mismatch:
        resolve_file_language("main.cpp", "python3")
    assert mismatch.value.code == "EXTENSION_LANGUAGE_MISMATCH"

    with pytest.raises(WorkspaceValidationError) as bad_ext:
        resolve_file_language("notes.txt")
    assert bad_ext.value.code == "INVALID_FILE_EXTENSION"

    with pytest.raises(WorkspaceValidationError) as bad_lang:
        resolve_file_language("main.cpp", "rust")
    assert bad_lang.value.code == "INVALID_WORKSPACE_LANGUAGE"


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "   ",
        " lead.cpp",
        "trail.cpp ",
        ".",
        "..",
        "a..b.cpp",
        "dir/file.cpp",
        "dir\\file.cpp",
        "bad\x00name.cpp",
        "bad\nname.cpp",
        ".cpp",
        "a" * 129,
    ],
)
def test_validate_node_name_rejects_invalid_inputs(bad_name: str) -> None:
    with pytest.raises(WorkspaceValidationError):
        validate_node_name(bad_name, "file")


def test_validate_folder_name_accepts_valid_and_rejects_path_traversal() -> None:
    assert validate_node_name("Dynamic Programming", "folder") == "Dynamic Programming"
    assert validate_node_name("图论模板", "folder") == "图论模板"
    for bad in ("", ".", "..", "a/b", "a\\b", "a..b", "x\tname"):
        with pytest.raises(WorkspaceValidationError):
            validate_node_name(bad, "folder")


def test_starter_templates_and_problem_filenames() -> None:
    assert "public class Main" in get_starter_template("java21")
    assert "int main()" in get_starter_template("cpp20")
    assert "int main()" in get_starter_template("cpp17")
    assert "def main()" in get_starter_template("python3")
    assert "package main" in get_starter_template("go")

    assert build_problem_solution_filename("P1001", "cpp20") == "P1001_solution.cpp"
    assert build_problem_solution_filename("P1001", "cpp17") == "P1001_solution.cpp"
    assert build_problem_solution_filename("P1001", "python3") == "P1001_solution.py"
    assert build_problem_solution_filename("P1001", "java21") == "P1001_solution.java"
    assert build_problem_solution_filename("P1001", "go") == "P1001_solution.go"


def test_measure_content_enforces_utf8_byte_limit() -> None:
    size, digest = measure_content("你好")
    assert size == 6
    assert len(digest) == 64

    exact_size, _ = measure_content("a" * MAX_FILE_BYTES)
    assert exact_size == MAX_FILE_BYTES

    with pytest.raises(WorkspaceValidationError) as over:
        measure_content("a" * (MAX_FILE_BYTES + 1))
    assert over.value.code == "WORKSPACE_FILE_TOO_LARGE"

    with pytest.raises(WorkspaceValidationError) as utf8_over:
        measure_content("中" * 43691)
    assert utf8_over.value.code == "WORKSPACE_FILE_TOO_LARGE"


def test_folder_depth_subtree_height_and_descendant_helpers() -> None:
    parents = {1: None, 2: 1, 3: 2, 4: 3, 5: 4}
    assert compute_folder_depth(None, parents) == 0
    assert compute_folder_depth(1, parents) == 1
    assert compute_folder_depth(5, parents) == 5

    children = {
        None: [(1, "folder")],
        1: [(2, "folder"), (10, "file")],
        2: [(3, "folder"), (11, "file")],
        3: [(12, "file")],
    }
    assert compute_subtree_folder_height(1, children) == 3
    assert compute_subtree_folder_height(2, children) == 2
    assert compute_subtree_folder_height(3, children) == 1

    assert is_descendant(5, 1, parents) is True
    assert is_descendant(1, 5, parents) is False
    assert is_descendant(None, 1, parents) is False


def test_unique_name_generators_are_case_insensitive_and_bounded() -> None:
    assert build_unique_filename("Main.cpp", ["main.cpp"]) == "Main_2.cpp"
    assert (
        build_unique_filename("main.cpp", ["main.cpp"], prefer_copy_suffix=True)
        == "main_copy.cpp"
    )
    assert (
        build_unique_filename(
            "main.cpp",
            ["main.cpp", "MAIN_COPY.CPP"],
            prefer_copy_suffix=True,
        )
        == "main_copy_2.cpp"
    )
    assert build_unique_folder_name("DP", ["dp", "DP_2"]) == "DP_3"
    assert build_unique_folder_name("DP", ["DP"], prefer_copy_suffix=True) == "DP_copy"
    assert (
        build_unique_folder_name("DP", ["DP", "dp_copy"], prefer_copy_suffix=True) == "DP_copy_2"
    )

    long_name = ("x" * 124) + ".cpp"
    dup = build_unique_filename(long_name, [long_name], prefer_copy_suffix=True)
    assert len(dup) <= 128
    assert dup.endswith(".cpp")

    long_folder = "f" * 128
    dup_folder = build_unique_folder_name(long_folder, [long_folder], prefer_copy_suffix=True)
    assert len(dup_folder) <= 128
    assert dup_folder.endswith("_copy")


def test_worker_registers_workspace_trash_gc_task(sample_settings: Settings) -> None:
    tasks = build_default_worker_tasks(sample_settings)
    names = [task.name for task in tasks]
    assert "orphan_media_asset_gc" in names
    assert "workspace_trash_gc" in names
