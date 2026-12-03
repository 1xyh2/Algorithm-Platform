from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

MAX_FOLDER_DEPTH = 5
MAX_FILES_PER_USER = 300
MAX_FILE_BYTES = 128 * 1024
MAX_TOTAL_BYTES = 10 * 1024 * 1024
MAX_NODE_NAME_LENGTH = 128
PROBLEMS_FOLDER_NAME = "Problems"
DEFAULT_WORKSPACE_LANGUAGE = "cpp20"


class WorkspaceValidationError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class LanguageFamilySpec:
    family: str
    extension: str
    languages: tuple[str, ...]
    default_language: str


LANGUAGE_FAMILIES: tuple[LanguageFamilySpec, ...] = (
    LanguageFamilySpec(
        family="cpp",
        extension=".cpp",
        languages=("cpp17", "cpp20"),
        default_language="cpp20",
    ),
    LanguageFamilySpec(
        family="python",
        extension=".py",
        languages=("python3",),
        default_language="python3",
    ),
    LanguageFamilySpec(
        family="java",
        extension=".java",
        languages=("java21",),
        default_language="java21",
    ),
    LanguageFamilySpec(
        family="go",
        extension=".go",
        languages=("go",),
        default_language="go",
    ),
)

EXTENSION_TO_FAMILY: dict[str, LanguageFamilySpec] = {
    spec.extension: spec for spec in LANGUAGE_FAMILIES
}
LANGUAGE_TO_FAMILY: dict[str, LanguageFamilySpec] = {
    lang: spec for spec in LANGUAGE_FAMILIES for lang in spec.languages
}
VALID_LANGUAGES: frozenset[str] = frozenset(LANGUAGE_TO_FAMILY.keys())

STARTER_TEMPLATES: dict[str, str] = {
    "cpp17": (
        "#include <iostream>\n"
        "\n"
        "int main() {\n"
        "    std::ios::sync_with_stdio(false);\n"
        "    std::cin.tie(nullptr);\n"
        "\n"
        "    return 0;\n"
        "}\n"
    ),
    "cpp20": (
        "#include <iostream>\n"
        "\n"
        "int main() {\n"
        "    std::ios::sync_with_stdio(false);\n"
        "    std::cin.tie(nullptr);\n"
        "\n"
        "    return 0;\n"
        "}\n"
    ),
    "python3": (
        "import sys\n"
        "\n"
        "\n"
        "def main() -> None:\n"
        "    data = sys.stdin.read().split()\n"
        "    _ = data\n"
        "\n"
        "\n"
        'if __name__ == "__main__":\n'
        "    main()\n"
    ),
    "java21": (
        "import java.io.BufferedReader;\n"
        "import java.io.InputStreamReader;\n"
        "\n"
        "public class Main {\n"
        "    public static void main(String[] args) throws Exception {\n"
        "        BufferedReader br = new BufferedReader(new InputStreamReader(System.in));\n"
        "        String line = br.readLine();\n"
        "    }\n"
        "}\n"
    ),
    "go": (
        "package main\n"
        "\n"
        "import (\n"
        '\t"bufio"\n'
        '\t"os"\n'
        ")\n"
        "\n"
        "func main() {\n"
        "\tin := bufio.NewReader(os.Stdin)\n"
        "\t_ = in\n"
        "}\n"
    ),
}


def get_starter_template(language: str) -> str:
    if language not in STARTER_TEMPLATES:
        raise WorkspaceValidationError(
            "INVALID_WORKSPACE_LANGUAGE",
            f"Unsupported workspace language '{language}'",
        )
    return STARTER_TEMPLATES[language]


def normalize_preferred_language(raw: str | None) -> str:
    if raw and raw in VALID_LANGUAGES:
        return raw
    return DEFAULT_WORKSPACE_LANGUAGE


def split_file_stem_and_ext(filename: str) -> tuple[str, str]:
    dot_idx = filename.rfind(".")
    if dot_idx <= 0 or dot_idx == len(filename) - 1:
        return filename, ""
    return filename[:dot_idx], filename[dot_idx:]


def validate_node_name(raw_name: str, node_type: str) -> str:
    if not isinstance(raw_name, str) or not raw_name:
        raise WorkspaceValidationError("INVALID_NODE_NAME", "Name must not be empty")
    if raw_name != raw_name.strip():
        raise WorkspaceValidationError(
            "INVALID_NODE_NAME",
            "Name must not have leading or trailing whitespace",
        )
    if len(raw_name) > MAX_NODE_NAME_LENGTH:
        raise WorkspaceValidationError(
            "INVALID_NODE_NAME",
            f"Name must be at most {MAX_NODE_NAME_LENGTH} characters",
        )
    if raw_name in (".", "..") or ".." in raw_name or "/" in raw_name or "\\" in raw_name:
        raise WorkspaceValidationError(
            "INVALID_NODE_NAME",
            "Name must not contain '/', '\\', or '..'",
        )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_name):
        raise WorkspaceValidationError(
            "INVALID_NODE_NAME",
            "Name must not contain control characters",
        )
    if node_type == "file":
        stem, ext = split_file_stem_and_ext(raw_name)
        if not stem or ext not in EXTENSION_TO_FAMILY:
            allowed = ", ".join(EXTENSION_TO_FAMILY.keys())
            raise WorkspaceValidationError(
                "INVALID_FILE_EXTENSION",
                f"File name must have a supported extension ({allowed})",
            )
    elif node_type != "folder":
        raise WorkspaceValidationError("INVALID_NODE_TYPE", f"Unsupported node type '{node_type}'")
    return raw_name


def resolve_file_language(
    filename: str,
    requested_language: str | None = None,
    *,
    current_language: str | None = None,
) -> str:
    validate_node_name(filename, "file")
    _stem, ext = split_file_stem_and_ext(filename)
    family = EXTENSION_TO_FAMILY[ext]

    if requested_language is not None:
        if requested_language not in VALID_LANGUAGES:
            raise WorkspaceValidationError(
                "INVALID_WORKSPACE_LANGUAGE",
                f"Unsupported workspace language '{requested_language}'",
            )
        if requested_language not in family.languages:
            allowed_langs = ", ".join(family.languages)
            raise WorkspaceValidationError(
                "EXTENSION_LANGUAGE_MISMATCH",
                f"Extension '{ext}' requires language in ({allowed_langs}), got '{requested_language}'",
            )
        return requested_language

    if current_language is not None and current_language in family.languages:
        return current_language
    return family.default_language


def build_problem_solution_filename(problem_code: str, language: str) -> str:
    spec = LANGUAGE_TO_FAMILY.get(language)
    if spec is None:
        raise WorkspaceValidationError(
            "INVALID_WORKSPACE_LANGUAGE",
            f"Unsupported workspace language '{language}'",
        )
    clean_code = problem_code.strip()
    candidate = f"{clean_code}_solution{spec.extension}"
    return validate_node_name(candidate, "file")


def iter_unique_name_candidates(
    desired_name: str,
    node_type: str,
    *,
    prefer_copy_suffix: bool = False,
    include_desired: bool = True,
) -> Iterator[str]:
    if node_type == "file":
        stem, ext = split_file_stem_and_ext(desired_name)
    else:
        stem, ext = desired_name, ""

    if include_desired and not prefer_copy_suffix:
        yield desired_name

    max_stem_len = MAX_NODE_NAME_LENGTH - len(ext)
    if prefer_copy_suffix:
        first_suffix = "_copy"
        trimmed = stem[: max(1, max_stem_len - len(first_suffix))]
        yield f"{trimmed}{first_suffix}{ext}"
        idx = 2
        while True:
            suffix = f"_copy_{idx}"
            trimmed = stem[: max(1, max_stem_len - len(suffix))]
            yield f"{trimmed}{suffix}{ext}"
            idx += 1

    idx = 2
    while True:
        suffix = f"_{idx}"
        trimmed = stem[: max(1, max_stem_len - len(suffix))]
        yield f"{trimmed}{suffix}{ext}"
        idx += 1


def build_unique_filename(
    desired_name: str,
    existing_sibling_names: Iterable[str],
    *,
    prefer_copy_suffix: bool = False,
) -> str:
    existing_lower = {name.lower() for name in existing_sibling_names}
    for candidate in iter_unique_name_candidates(
        desired_name,
        "file",
        prefer_copy_suffix=prefer_copy_suffix,
    ):
        if candidate.lower() not in existing_lower:
            return candidate
    raise AssertionError("unreachable")


def build_unique_folder_name(
    desired_name: str,
    existing_sibling_names: Iterable[str],
    *,
    prefer_copy_suffix: bool = False,
) -> str:
    existing_lower = {name.lower() for name in existing_sibling_names}
    for candidate in iter_unique_name_candidates(
        desired_name,
        "folder",
        prefer_copy_suffix=prefer_copy_suffix,
    ):
        if candidate.lower() not in existing_lower:
            return candidate
    raise AssertionError("unreachable")


def measure_content(content: str) -> tuple[int, str]:
    encoded = content.encode("utf-8")
    size_bytes = len(encoded)
    if size_bytes > MAX_FILE_BYTES:
        raise WorkspaceValidationError(
            "WORKSPACE_FILE_TOO_LARGE",
            f"File content exceeds maximum size of {MAX_FILE_BYTES} bytes",
        )
    digest = hashlib.sha256(encoded).hexdigest()
    return size_bytes, digest


def compute_folder_depth(
    folder_id: int | None,
    parent_by_id: dict[int, int | None],
) -> int:
    depth = 0
    seen: set[int] = set()
    cursor = folder_id
    while cursor is not None:
        if cursor in seen:
            raise WorkspaceValidationError(
                "WORKSPACE_CYCLE_DETECTED",
                "Folder hierarchy contains a cycle",
            )
        seen.add(cursor)
        depth += 1
        cursor = parent_by_id.get(cursor)
    return depth


def compute_subtree_folder_height(
    root_folder_id: int,
    children_by_parent: dict[int | None, list[tuple[int, str]]],
) -> int:
    max_height = 1
    stack: list[tuple[int, int]] = [(root_folder_id, 1)]
    seen: set[int] = set()
    while stack:
        current_id, height = stack.pop()
        if current_id in seen:
            continue
        seen.add(current_id)
        if height > max_height:
            max_height = height
        for child_id, child_type in children_by_parent.get(current_id, ()):
            if child_type == "folder":
                stack.append((child_id, height + 1))
    return max_height


def is_descendant(
    candidate_id: int | None,
    ancestor_id: int,
    parent_by_id: dict[int, int | None],
) -> bool:
    seen: set[int] = set()
    cursor = candidate_id
    while cursor is not None:
        if cursor == ancestor_id:
            return True
        if cursor in seen:
            return False
        seen.add(cursor)
        cursor = parent_by_id.get(cursor)
    return False
