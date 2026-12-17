import { readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { resolve } from "node:path";
import ts from "typescript";
import { expect, test } from "vitest";

const sourceDir = fileURLToPath(new URL("../src/", import.meta.url));
const fixtureDir = fileURLToPath(new URL("../../tests/fixtures/operator_views/", import.meta.url));

test("every view fixture is imported and assigned to an explicit type", () => {
  const filename = resolve(sourceDir, "contract.fixtures.ts");
  const source = ts.createSourceFile(filename, readFileSync(filename, "utf8"), ts.ScriptTarget.Latest);
  const typedBindings = new Set<string>();
  for (const statement of source.statements) {
    if (ts.isVariableStatement(statement)) {
      for (const { type, initializer } of statement.declarationList.declarations) {
        if (type && initializer && ts.isIdentifier(initializer)) {
          typedBindings.add(initializer.text);
        }
      }
    }
  }

  const typedImports = source.statements
    .filter(ts.isImportDeclaration)
    .filter(({ importClause }) => importClause?.name && typedBindings.has(importClause.name.text))
    .map(({ moduleSpecifier }) => ts.isStringLiteral(moduleSpecifier) ? resolve(sourceDir, moduleSpecifier.text) : "");
  const fixtures = readdirSync(fixtureDir, { recursive: true, encoding: "utf8" })
    .filter((name) => name.endsWith(".json"))
    .map((name) => resolve(fixtureDir, name));
  expect(typedImports.sort()).toEqual(fixtures.sort());
});

test("operator components render text and leave styles to the page shell", () => {
  const files = readdirSync(sourceDir, { recursive: true, encoding: "utf8" })
    .filter((name) => /\.[cm]?[jt]sx?$/.test(name));
  for (const file of files) {
    const source = readFileSync(resolve(sourceDir, file), "utf8");
    expect(source, file).not.toMatch(/\bdangerouslySetInnerHTML\b/);
    const imports = ts.preProcessFile(source, true, true).importedFiles;
    for (const { fileName } of imports) {
      expect(fileName, file).not.toMatch(/\.css(?:[?#]|$)/i);
    }
  }
});
