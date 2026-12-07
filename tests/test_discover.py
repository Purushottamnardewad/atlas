import subprocess

import pytest

from atlas.indexing.discover import NotAGitRepo, blob_sha, discover, list_files, module_name
from support import write_repo


@pytest.mark.parametrize(
    ("path", "package_dirs", "expected"),
    [
        ("pkg/mod.py", {"pkg"}, ("pkg.mod", False)),
        ("pkg/sub/mod.py", {"pkg", "pkg/sub"}, ("pkg.sub.mod", False)),
        ("pkg/__init__.py", {"pkg"}, ("pkg", True)),
        ("pkg/sub/__init__.py", {"pkg", "pkg/sub"}, ("pkg.sub", True)),
        # src layout: src/ has no __init__.py so it isn't part of the name
        ("src/pkg/mod.py", {"src/pkg"}, ("pkg.mod", False)),
        # the chain of packages stops at the first folder without __init__.py
        ("tests/unit/test_x.py", {"tests/unit"}, ("unit.test_x", False)),
        ("scripts/tool.py", set(), ("tool", False)),
        ("setup.py", set(), ("setup", False)),
    ],
)
def test_module_name(path, package_dirs, expected):
    assert module_name(path, package_dirs) == expected


def test_blob_sha_matches_git(tmp_path):
    write_repo(tmp_path, {"a.py": "print('hi')\n"})

    from_git = subprocess.run(
        ["git", "-C", str(tmp_path), "hash-object", "a.py"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()

    assert blob_sha((tmp_path / "a.py").read_bytes()) == from_git


def test_list_files_respects_gitignore_and_includes_new_files(tmp_path):
    write_repo(
        tmp_path,
        {
            ".gitignore": "build/\n*.log\n",
            "tracked.py": "",
            "build/generated.py": "",
            "debug.log": "",
        },
    )
    subprocess.run(["git", "-C", str(tmp_path), "add", "tracked.py"], check=True)
    (tmp_path / "brand_new.py").write_text("")

    assert list_files(tmp_path) == [".gitignore", "brand_new.py", "tracked.py"]


def test_list_files_skips_files_deleted_from_disk(tmp_path):
    write_repo(tmp_path, {"keep.py": "", "gone.py": ""})
    subprocess.run(["git", "-C", str(tmp_path), "add", "-A"], check=True)
    (tmp_path / "gone.py").unlink()

    assert list_files(tmp_path) == ["keep.py"]


def test_list_files_skips_symlinks(tmp_path):
    secret = tmp_path / "secret.env"
    secret.write_text("KEY=1\n")
    repo = tmp_path / "repo"
    write_repo(repo, {"real.py": "", "pkg/__init__.py": ""})
    (repo / "leak.py").symlink_to(secret)
    (repo / "inner.py").symlink_to(repo / "real.py")
    (repo / "linked").symlink_to(tmp_path, target_is_directory=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)

    assert list_files(repo) == ["pkg/__init__.py", "real.py"]
    assert {f.path for f in discover(repo)} == {"pkg/__init__.py", "real.py"}


def test_discover_only_returns_source_files(tmp_path):
    write_repo(
        tmp_path,
        {
            "pkg/__init__.py": "",
            "pkg/mod.py": "",
            "README.md": "",
            "data.json": "{}",
        },
    )

    found = {(f.path, f.module, f.is_package) for f in discover(tmp_path)}

    assert found == {("pkg/__init__.py", "pkg", True), ("pkg/mod.py", "pkg.mod", False)}


def test_typescript_files_are_named_after_their_path(tmp_path):
    write_repo(
        tmp_path,
        {
            "web/src/index.ts": "",
            "web/src/api.ts": "",
            "web/src/store/index.tsx": "",
            "web/src/store/cache.test.ts": "",
            "web/src/types.d.ts": "",
            "web/src/legacy.js": "",
        },
    )

    found = {(f.path, f.language, f.module, f.is_package) for f in discover(tmp_path)}

    assert found == {
        ("web/src/index.ts", "typescript", "web.src", True),
        ("web/src/api.ts", "typescript", "web.src.api", False),
        ("web/src/store/index.tsx", "typescript", "web.src.store", True),
        # a dot would cut the module name in two
        ("web/src/store/cache.test.ts", "typescript", "web.src.store.cache_test", False),
        ("web/src/types.d.ts", "typescript", "web.src.types", False),
    }


def test_folder_that_is_not_a_repo(tmp_path):
    with pytest.raises(NotAGitRepo):
        discover(tmp_path)
