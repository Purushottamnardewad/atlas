"""Find the source files in a repo and work out what each one is called as a module."""

import hashlib
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from atlas.parsing.typescript import SUFFIXES as TYPESCRIPT_SUFFIXES
from atlas.parsing.typescript import module_for_path

LANGUAGES = {".py": "python", **dict.fromkeys(TYPESCRIPT_SUFFIXES, "typescript")}

# generated or vendored blobs. nothing useful to index and slow to walk
MAX_FILE_BYTES = 1_500_000


class NotAGitRepo(Exception):
    pass


@dataclass(slots=True, frozen=True)
class SourceFile:
    path: str  # relative to the repo root, forward slashes
    language: str
    module: str
    is_package: bool


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise NotAGitRepo(f"{root} is not inside a git repository")
    return result.stdout


def head_commit(root: Path) -> str | None:
    try:
        return _git(root, "rev-parse", "HEAD").strip() or None
    except NotAGitRepo:
        # a repo with no commits yet
        return None


def list_files(root: Path) -> list[str]:
    """Tracked files plus new ones that aren't ignored, relative to root."""
    out = _git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    paths = {p for p in out.split("\0") if p}
    # deleted-but-not-staged files are still in the index, and submodules show
    # up as a path that is a directory
    return sorted(p for p in paths if _inside(root, p))


def _inside(root: Path, path: str) -> bool:
    """A regular file that is really in the repo.

    A symlink is left out even when it points inside. One that points out could
    be named x.py and lead to any file this machine can read, which would then
    be indexed and handed to whoever asks for its source.
    """
    full = root / path
    if full.is_symlink() or not full.is_file():
        return False
    return full.resolve().is_relative_to(root.resolve())


def blob_sha(data: bytes) -> str:
    """Same hash git gives the content, so it matches `git ls-files -s`."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def module_name(path: str, package_dirs: set[str]) -> tuple[str, bool]:
    """Dotted module name for a file, and whether it is a package __init__.

    Walks up for as long as the folders have an __init__.py, so both
    `pkg/sub/mod.py` and `src/pkg/sub/mod.py` come out as `pkg.sub.mod`. A file
    in a folder with no __init__.py is just its own name, which is how it would
    be imported with that folder on sys.path.
    """
    parts = PurePosixPath(path).parts
    dirs, filename = parts[:-1], parts[-1]
    is_package = filename == "__init__.py"

    package: list[str] = []
    depth = len(dirs)
    while depth > 0 and "/".join(dirs[:depth]) in package_dirs:
        package.insert(0, dirs[depth - 1])
        depth -= 1

    if is_package:
        return ".".join(package) or "__init__", True
    return ".".join([*package, PurePosixPath(filename).stem]), False


def discover(root: Path) -> list[SourceFile]:
    paths = [p for p in list_files(root) if PurePosixPath(p).suffix in LANGUAGES]
    package_dirs = {
        str(PurePosixPath(p).parent) for p in paths if PurePosixPath(p).name == "__init__.py"
    }
    found = []
    for path in paths:
        if (root / path).stat().st_size > MAX_FILE_BYTES:
            continue
        language = LANGUAGES[PurePosixPath(path).suffix]
        if language == "python":
            module, is_package = module_name(path, package_dirs)
        else:
            # TypeScript has no packages to walk up through: a file is its path
            module, is_package = module_for_path(path)
        found.append(SourceFile(path, language, module, is_package))
    return found
