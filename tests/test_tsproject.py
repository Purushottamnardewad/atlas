import json

from atlas.indexing.tsproject import TsProject, _strip_comments
from support import write_repo


def test_tsconfig_is_read_despite_comments_and_trailing_commas():
    text = """
    {
      // where the app lives
      "compilerOptions": {
        "baseUrl": ".", /* relative to this file */
        "paths": { "@/*": ["./src/*"], "docs": ["https://example.com//x"], },
      },
    }
    """

    assert json.loads(_strip_comments(text)) == {
        "compilerOptions": {
            "baseUrl": ".",
            "paths": {"@/*": ["./src/*"], "docs": ["https://example.com//x"]},
        }
    }


def test_paths_and_base_url_map_an_import_to_a_module(tmp_path):
    write_repo(
        tmp_path,
        {
            "web/tsconfig.json": """
                { "compilerOptions": {
                    "baseUrl": "src",
                    "paths": {
                      "@/*": ["*"],
                      "@ui": ["components/index"],
                      "@ui/*": ["components/*"]
                    }
                } }
            """,
            "web/src/lib/api.ts": "",
            "web/src/components/index.ts": "",
            "web/src/components/Button.tsx": "",
            "other/src/lib/api.ts": "",
        },
    )
    modules = {
        "web.src.lib.api",
        "web.src.components",
        "web.src.components.Button",
        "other.src.lib.api",
    }
    project = TsProject(tmp_path, modules)
    here = "web/src/pages/home.tsx"

    assert project.resolve(here, "@/lib/api") == "web.src.lib.api"
    assert project.resolve(here, "@ui") == "web.src.components"
    assert project.resolve(here, "@ui/Button") == "web.src.components.Button"
    # no pattern, but baseUrl makes it a path from src
    assert project.resolve(here, "lib/api.js") == "web.src.lib.api"
    assert project.resolve(here, "react") is None
    assert project.resolve(here, "@/lib/missing") is None
    # a file outside that tsconfig's folder is not covered by it
    assert project.resolve("other/src/main.ts", "@/lib/api") is None


def test_a_tsconfig_inherits_what_it_extends(tmp_path):
    write_repo(
        tmp_path,
        {
            "tsconfig.base.json": '{ "compilerOptions": { "paths": { "~/*": ["./shared/*"] } } }',
            "app/tsconfig.json": '{ "extends": "../tsconfig.base.json" }',
            "shared/dates.ts": "",
        },
    )
    project = TsProject(tmp_path, {"shared.dates"})

    assert project.resolve("app/src/main.ts", "~/dates") == "shared.dates"


def test_workspace_packages_are_found_by_their_package_json_name(tmp_path):
    write_repo(
        tmp_path,
        {
            "packages/ui/package.json": '{ "name": "@acme/ui", "main": "./dist/index.js" }',
            "packages/ui/src/index.ts": "",
            "packages/ui/src/theme.ts": "",
            "packages/core/package.json": '{ "name": "acme-core", "main": "lib/entry.js" }',
            "packages/core/src/entry.ts": "",
        },
    )
    modules = {"packages.ui.src", "packages.ui.src.theme", "packages.core.src.entry"}
    project = TsProject(tmp_path, modules)
    here = "apps/web/main.ts"

    assert project.resolve(here, "@acme/ui") == "packages.ui.src"
    assert project.resolve(here, "@acme/ui/theme") == "packages.ui.src.theme"
    # main points into the build output. the source it was built from is what we have
    assert project.resolve(here, "acme-core") == "packages.core.src.entry"
    assert project.resolve(here, "@acme/other") is None
