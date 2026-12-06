#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import ts from "typescript";

const WEB_ROOT = path.resolve(import.meta.dirname, "..");
const SCAN_TARGETS = [
  path.join(WEB_ROOT, "src/components/ui"),
  path.join(WEB_ROOT, "src/components/AppShell.tsx"),
  path.join(WEB_ROOT, "src/components/LoginForm.tsx"),
  path.join(WEB_ROOT, "src/components/ChangePasswordForm.tsx"),
  path.join(WEB_ROOT, "src/components/DashboardHomeView.tsx"),
  path.join(WEB_ROOT, "src/components/HomeActivityCards.tsx"),
  path.join(WEB_ROOT, "src/components/SubmissionDetailDrawer.tsx"),
  path.join(WEB_ROOT, "src/app/page.tsx"),
  path.join(WEB_ROOT, "src/app/login/page.tsx"),
  path.join(WEB_ROOT, "src/app/change-password/page.tsx"),
  path.join(WEB_ROOT, "src/app/403/page.tsx"),
  path.join(WEB_ROOT, "src/app/dashboard/page.tsx"),
];

const FORBIDDEN_SUBTITLE_CLASSES = /\b(page-subtitle|muted-note|auth-subtitle)\b/;
const TINY_TEXT_CLASS = /\b(text-xs|text-\[1[012]px\])\b/;
const MUTED_COLOR_CLASS = /(ink-secondary|ink-tertiary|text-slate|text-gray|text-zinc)/;
const VISIBLE_ATTR_NAMES = new Set(["placeholder", "aria-label", "title"]);

const ALLOWED_ENGLISH_TOKENS = new Set([
  "Luogu",
  "Father",
  "OI",
  "AC",
  "WA",
  "TLE",
  "MLE",
  "RE",
  "CE",
  "OLE",
  "PE",
  "SE",
  "CF",
  "ICPC",
  "IOI",
  "SPJ",
  "Python",
  "Java",
  "ms",
  "KB",
  "MB",
  "GB",
  "API",
  "ID",
]);

function collectTsxFiles(targetPath) {
  if (!fs.existsSync(targetPath)) {
    throw new Error(`UI lint target does not exist: ${path.relative(WEB_ROOT, targetPath)}`);
  }
  const stat = fs.statSync(targetPath);
  if (stat.isFile()) {
    return targetPath.endsWith(".tsx") ? [targetPath] : [];
  }
  const results = [];
  for (const entry of fs.readdirSync(targetPath, { withFileTypes: true })) {
    const full = path.join(targetPath, entry.name);
    if (entry.isDirectory()) {
      results.push(...collectTsxFiles(full));
    } else if (entry.name.endsWith(".tsx")) {
      results.push(full);
    }
  }
  return results;
}

function isDisallowedEnglishPhrase(rawText) {
  const cleaned = rawText
    .replace(/Luogu Father/g, " ")
    .replace(/C\+\+/g, " ")
    .replace(/\b(?:OI|AC|WA|TLE|MLE|RE|CE|OLE|PE|SE|CF|ICPC|IOI|SPJ|API|ID|ms|KB|MB|GB)\b/g, " ")
    .replace(/\b[A-Z]\d{3,5}\b/g, " ")
    .trim();

  if (!cleaned) {
    return false;
  }
  const words = cleaned.match(/[A-Za-z]{3,}/g) ?? [];
  return words.some((word) => !ALLOWED_ENGLISH_TOKENS.has(word));
}

function extractStringValues(node) {
  if (!node) return [];
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
    return [node.text];
  }
  if (ts.isTemplateExpression(node)) {
    return [
      node.head.text,
      ...node.templateSpans.flatMap((span) => [
        ...extractStringValues(span.expression),
        span.literal.text,
      ]),
    ];
  }
  if (ts.isConditionalExpression(node)) {
    return [...extractStringValues(node.whenTrue), ...extractStringValues(node.whenFalse)];
  }
  if (ts.isParenthesizedExpression(node)) {
    return extractStringValues(node.expression);
  }
  if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.BarBarToken) {
    return [...extractStringValues(node.left), ...extractStringValues(node.right)];
  }
  if (ts.isJsxExpression(node) && node.expression) {
    return extractStringValues(node.expression);
  }
  return [];
}

function getAttrStringValue(attrs, name) {
  for (const prop of attrs.properties) {
    if (ts.isJsxAttribute(prop) && prop.name.getText() === name && prop.initializer) {
      return extractStringValues(prop.initializer).join(" ");
    }
  }
  return "";
}

function lintFile(filePath) {
  const rel = path.relative(WEB_ROOT, filePath);
  const content = fs.readFileSync(filePath, "utf8");
  const sourceFile = ts.createSourceFile(filePath, content, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const issues = [];

  const lineOf = (node) => sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile)).line + 1;

  function visit(node) {
    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      const tagName = node.tagName.getText(sourceFile);
      const className = getAttrStringValue(node.attributes, "className");

      if (className && FORBIDDEN_SUBTITLE_CLASSES.test(className)) {
        issues.push(
          `${rel}:${lineOf(node)} [no-small-explanatory-copy] 禁止使用旧版小字说明类 (${className.trim()})`,
        );
      }

      if (
        tagName === "p" &&
        className &&
        TINY_TEXT_CLASS.test(className) &&
        MUTED_COLOR_CLASS.test(className)
      ) {
        const role = getAttrStringValue(node.attributes, "role");
        const uiState = getAttrStringValue(node.attributes, "data-ui-state");
        if (role !== "alert" && uiState !== "empty") {
          issues.push(
            `${rel}:${lineOf(node)} [no-small-explanatory-copy] 禁止在页面中添加灰色小字解释段落`,
          );
        }
      }

      for (const prop of node.attributes.properties) {
        if (!ts.isJsxAttribute(prop) || !prop.initializer) continue;
        const attrName = prop.name.getText(sourceFile);
        if (!VISIBLE_ATTR_NAMES.has(attrName)) continue;
        for (const text of extractStringValues(prop.initializer)) {
          if (isDisallowedEnglishPhrase(text)) {
            issues.push(
              `${rel}:${lineOf(prop)} [no-leaked-english-ui] 属性 ${attrName} 包含未汉化英文: "${text.trim()}"`,
            );
          }
        }
      }
    }

    if (ts.isJsxText(node)) {
      const candidate = node.text.trim();
      if (candidate && isDisallowedEnglishPhrase(candidate)) {
        issues.push(
          `${rel}:${lineOf(node)} [no-leaked-english-ui] 界面文本包含未汉化英文: "${candidate}"`,
        );
      }
    }

    if (ts.isJsxExpression(node) && node.parent && (ts.isJsxElement(node.parent) || ts.isJsxFragment(node.parent))) {
      for (const text of extractStringValues(node)) {
        const candidate = text.trim();
        if (candidate && isDisallowedEnglishPhrase(candidate)) {
          issues.push(
            `${rel}:${lineOf(node)} [no-leaked-english-ui] 界面文本包含未汉化英文: "${candidate}"`,
          );
        }
      }
    }

    ts.forEachChild(node, visit);
  }

  visit(sourceFile);
  return issues;
}

const files = SCAN_TARGETS.flatMap(collectTsxFiles);
const allIssues = files.flatMap(lintFile);

if (allIssues.length > 0) {
  console.error("UI Linter 检查未通过:\n" + allIssues.map((i) => `  - ${i}`).join("\n"));
  process.exit(1);
}

console.log(`lint:ui 通过 (${files.length} 个已迁移组件与页面文件，零冗余小字、零未汉化英文 UI)`);
