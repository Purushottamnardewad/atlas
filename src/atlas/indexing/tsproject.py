"""Work out which file a non-relative TypeScript import means.

`import { api } from "@/lib/api"` could be an npm package or a file in the
repository, and only the project's configuration says which. Three things
can map it to a file, tried in this order:

  paths      "@/*": ["./src/*"] in the nearest tsconfig.json
  baseUrl    "lib/api" read as a path from the tsconfig's baseUrl
  workspace  "@acme/ui" is the name in some package.json in the repository

Anything none of them places is somebody else's package and stays external.
This reads configuration only. It does not look in node_modules.
"""

import json
import posixpath
from dataclasses import dataclass, field
from pathlib import Path

from atlas.indexing.discover import list_files
from atlas.parsing.typescript import module_for_segments, path_segments

_CONFIG_NAMES = ("tsconfig.json", "jsconfig.json")
# where a package keeps the source its build output was made from
_BUILD_FOLDERS = ("dist", "lib", "build", "out", "esm", "cjs")
_MAX_EXTENDS = 5


@dataclass(slots=True)
class _Config:
    directory: str  # of the tsconfig, relative to the repo root. "" at the top
    base: str | None = None  # baseUrl, as a path from the root
    # pattern -> where it points, already joined with the folder they are relative to
    paths: dict[str, list[str]] = field(default_factory=dict)


class TsProject:
    def __init__(self, root: Path, modules: set[str]) -> None:
        self.root = root
        self.modules = modules
        listed = list_files(root)
        self.configs = {
            posixpath.dirname(path): config
            for path in listed
            if posixpath.basename(path) in _CONFIG_NAMES
            and (config := self._load(path)) is not None
        }
        # package name -> its folder, and what its package.json calls the entry
        self.packages: dict[str, tuple[str, list[str]]] = {}
        for path in listed:
            if posixpath.basename(path) != "package.json" or "node_modules" in path.split("/"):
                continue
            data = _read_json(root / path)
            if isinstance(data, dict) and isinstance(data.get("name"), str):
                entries = [data.get(key) for key in ("source", "types", "module", "main")]
                found = [e for e in entries if isinstance(e, str)]
                self.packages[data["name"]] = (posixpath.dirname(path), found)

    def resolve(self, importer: str, written: str) -> str | None:
        """The module a bare import means, or None when it is not in the repository."""
        config = self._config_for(importer)
        if config is not None:
            for candidate in self._through_paths(config, written):
                module = self._module_at(candidate)
                if module:
                    return module
            if config.base is not None:
                module = self._module_at(posixpath.join(config.base, written))
                if module:
                    return module
        return self._through_workspace(written)

    # -- tsconfig ----------------------------------------------------------

    def _config_for(self, importer: str) -> _Config | None:
        """The closest tsconfig above a file that says anything about imports."""
        folder = posixpath.dirname(importer)
        while True:
            config = self.configs.get(folder)
            if config is not None and (config.paths or config.base is not None):
                return config
            if not folder:
                return None
            folder = posixpath.dirname(folder)

    def _load(self, path: str, depth: int = 0) -> _Config | None:
        data = _read_json(self.root / path)
        if not isinstance(data, dict):
            return None
        directory = posixpath.dirname(path)
        config = _Config(directory)

        # what this file does not set, the one it extends does
        parent = data.get("extends")
        if isinstance(parent, str) and parent.startswith(".") and depth < _MAX_EXTENDS:
            target = posixpath.normpath(posixpath.join(directory, parent))
            if not target.endswith(".json"):
                target += ".json"
            inherited = self._load(target, depth + 1) if (self.root / target).is_file() else None
            if inherited is not None:
                config.base, config.paths = inherited.base, inherited.paths

        options = data.get("compilerOptions")
        if not isinstance(options, dict):
            return config
        if isinstance(options.get("baseUrl"), str):
            config.base = _clean(posixpath.join(directory, options["baseUrl"]))
        if isinstance(options.get("paths"), dict):
            # relative to baseUrl when there is one, to the tsconfig otherwise
            anchor = config.base if config.base is not None else directory
            config.paths = {
                pattern: [_clean(posixpath.join(anchor, t)) for t in targets if isinstance(t, str)]
                for pattern, targets in options["paths"].items()
                if isinstance(targets, list)
            }
        return config

    def _through_paths(self, config: _Config, written: str) -> list[str]:
        best: tuple[int, str, str] | None = None
        for pattern in config.paths:
            prefix, star, suffix = pattern.partition("*")
            if not star:
                if pattern == written:
                    return config.paths[pattern]
                continue
            fits = (
                written.startswith(prefix)
                and written.endswith(suffix)
                and len(written) >= len(prefix) + len(suffix)
            )
            # the longest prefix wins, as it does for the compiler
            if fits and (best is None or len(prefix) > best[0]):
                best = (len(prefix), pattern, written[len(prefix) : len(written) - len(suffix)])
        if best is None:
            return []
        return [target.replace("*", best[2]) for target in config.paths[best[1]]]

    # -- workspace packages ------------------------------------------------

    def _through_workspace(self, written: str) -> str | None:
        parts = written.split("/")
        size = 2 if written.startswith("@") else 1
        name, inside = "/".join(parts[:size]), "/".join(parts[size:])
        if name not in self.packages:
            return None
        folder, entries = self.packages[name]
        if inside:
            candidates = [posixpath.join(folder, inside), posixpath.join(folder, "src", inside)]
        else:
            candidates = [posixpath.join(folder, "src", "index"), posixpath.join(folder, "index")]
            for entry in entries:
                candidates.append(posixpath.join(folder, entry))
                # main says dist/index.js, the file we have is src/index.ts
                first, _, rest = entry.removeprefix("./").partition("/")
                if first in _BUILD_FOLDERS and rest:
                    candidates.append(posixpath.join(folder, "src", rest))
        for candidate in candidates:
            module = self._module_at(candidate)
            if module:
                return module
        return None

    def _module_at(self, path: str) -> str | None:
        """The module at a path written without (or with) its extension, if we have it."""
        path = _clean(path)
        if path.startswith(".."):
            return None
        module = module_for_segments(path_segments(path))
        return module if module in self.modules else None


def _clean(path: str) -> str:
    normal = posixpath.normpath(path)
    return "" if normal == "." else normal


def _read_json(path: Path) -> object:
    try:
        return json.loads(_strip_comments(path.read_text(encoding="utf-8", errors="replace")))
    except (OSError, ValueError):
        return None


def _strip_comments(text: str) -> str:
    """Make a tsconfig plain JSON: no comments, no trailing commas.

    Done character by character because "@/*" and "https://..." are ordinary
    strings in these files, and both look like the start of a comment.
    """
    out: list[str] = []
    i, size = 0, len(text)
    in_string = False
    while i < size:
        char = text[i]
        if in_string:
            out.append(char)
            if char == "\\" and i + 1 < size:
                out.append(text[i + 1])
                i += 1
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
            out.append(char)
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = size if end == -1 else end
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = size if end == -1 else end + 2
            continue
        elif char == ",":
            # a comma with nothing after it but space and a closing bracket
            rest = text[i + 1 :].lstrip()
            while rest.startswith(("//", "/*")):
                cut = rest.find("\n") if rest.startswith("//") else rest.find("*/") + 1
                rest = rest[cut + 1 :].lstrip() if cut > 0 else ""
            if not rest.startswith(("}", "]")):
                out.append(char)
        else:
            out.append(char)
        i += 1
    return "".join(out)
