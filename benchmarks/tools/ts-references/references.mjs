// Find every reference to a list of symbols with the TypeScript language service,
// the same engine an editor's "find all references" uses.
//
// stdin:   {"root": "/abs/repo", "files": ["src/a.ts", ...],
//           "targets": [{"id": 0, "path": "src/a.ts", "name": "run", "start": 10, "end": 24}]}
// stdout:  one JSON object per line, {"id": 0, "references": [["src/b.ts", 31], ...]}
//          references is null when the declaration could not be found
//
// The definition itself is left out, and so is anything outside the repository.

import fs from "node:fs";
import path from "node:path";
import ts from "typescript";

const input = JSON.parse(fs.readFileSync(0, "utf8"));
const root = input.root;
const files = input.files.map((file) => path.join(root, file));

// the project's own settings where it has them (jsx, paths), so imports resolve
// the way they do for its authors
let options = {};
const config = path.join(root, "tsconfig.json");
if (fs.existsSync(config)) {
  const read = ts.readConfigFile(config, ts.sys.readFile);
  if (!read.error) options = ts.parseJsonConfigFileContent(read.config, ts.sys, root).options;
}
// node_modules is usually not installed where this runs. don't go looking for
// type packages, and don't stop over what is missing
options = { ...options, noEmit: true, skipLibCheck: true, types: [] };

const snapshots = new Map();
const host = {
  getScriptFileNames: () => files,
  getScriptVersion: () => "1",
  getScriptSnapshot(name) {
    if (!snapshots.has(name)) {
      const text = fs.existsSync(name) ? fs.readFileSync(name, "utf8") : undefined;
      snapshots.set(name, text === undefined ? undefined : ts.ScriptSnapshot.fromString(text));
    }
    return snapshots.get(name);
  },
  getCurrentDirectory: () => root,
  getCompilationSettings: () => options,
  getDefaultLibFileName: (o) => ts.getDefaultLibFilePath(o),
  fileExists: ts.sys.fileExists,
  readFile: ts.sys.readFile,
  readDirectory: ts.sys.readDirectory,
  directoryExists: ts.sys.directoryExists,
  getDirectories: ts.sys.getDirectories,
};
const service = ts.createLanguageService(host, ts.createDocumentRegistry());
const program = service.getProgram();

const declares = (node) =>
  ts.isFunctionDeclaration(node) ||
  ts.isClassDeclaration(node) ||
  ts.isInterfaceDeclaration(node) ||
  ts.isTypeAliasDeclaration(node) ||
  ts.isEnumDeclaration(node) ||
  ts.isVariableDeclaration(node) ||
  ts.isMethodDeclaration(node) ||
  ts.isMethodSignature(node) ||
  ts.isPropertyDeclaration(node) ||
  ts.isPropertySignature(node) ||
  ts.isGetAccessorDeclaration(node) ||
  ts.isSetAccessorDeclaration(node);

// the name of the first declaration called `name` between two lines
function declaredName(source, name, start, end) {
  let found;
  const visit = (node) => {
    if (found) return;
    const named = node.name;
    if (declares(node) && named && (ts.isIdentifier(named) || ts.isPrivateIdentifier(named))) {
      const line = source.getLineAndCharacterOfPosition(named.getStart(source)).line + 1;
      if (named.text === name && line >= start && line <= end) {
        found = named;
        return;
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

for (const target of input.targets) {
  const file = path.join(root, target.path);
  const source = program.getSourceFile(file);
  const name = source && declaredName(source, target.name, target.start, target.end);
  let references = null;
  if (name) {
    references = [];
    for (const group of service.findReferences(file, name.getStart(source)) ?? []) {
      for (const reference of group.references) {
        if (reference.isDefinition) continue;
        const relative = path.relative(root, reference.fileName).split(path.sep).join("/");
        const inside = program.getSourceFile(reference.fileName);
        if (!inside || relative.startsWith("..") || relative.includes("node_modules/")) continue;
        const line = inside.getLineAndCharacterOfPosition(reference.textSpan.start).line + 1;
        references.push([relative, line]);
      }
    }
  }
  process.stdout.write(JSON.stringify({ id: target.id, references }) + "\n");
}
