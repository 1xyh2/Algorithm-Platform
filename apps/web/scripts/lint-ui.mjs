#!/usr/bin/env node
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import ts from "typescript";

export const WEB_ROOT = path.resolve(import.meta.dirname, "..");
export const SCAN_TARGETS = [
  path.join(WEB_ROOT, "src/components/ui"),
  path.join(WEB_ROOT, "src/components/live"),
  path.join(WEB_ROOT, "src/components/AppShell.tsx"),
  path.join(WEB_ROOT, "src/components/LoginForm.tsx"),
  path.join(WEB_ROOT, "src/components/ChangePasswordForm.tsx"),
  path.join(WEB_ROOT, "src/components/DashboardHomeView.tsx"),
  path.join(WEB_ROOT, "src/components/TeachHomeView.tsx"),
  path.join(WEB_ROOT, "src/components/OrgHomeView.tsx"),
  path.join(WEB_ROOT, "src/components/AdminHomeView.tsx"),
  path.join(WEB_ROOT, "src/components/HomeActivityCards.tsx"),
  path.join(WEB_ROOT, "src/components/SubmissionDetailDrawer.tsx"),
  path.join(WEB_ROOT, "src/components/OrgUsersView.tsx"),
  path.join(WEB_ROOT, "src/components/OrgClassesView.tsx"),
  path.join(WEB_ROOT, "src/components/OrgSettingsView.tsx"),
  path.join(WEB_ROOT, "src/components/CredentialReceiptPanel.tsx"),
  path.join(WEB_ROOT, "src/components/ImportTokensView.tsx"),
  path.join(WEB_ROOT, "src/components/AdminOrgsView.tsx"),
  path.join(WEB_ROOT, "src/components/AdminGovernanceView.tsx"),
  path.join(WEB_ROOT, "src/components/AdminAuditLogsView.tsx"),
  path.join(WEB_ROOT, "src/components/AdminSystemHealthView.tsx"),
  path.join(WEB_ROOT, "src/components/RolePortalViews.tsx"),
  path.join(WEB_ROOT, "src/components/CodeTemplatesView.tsx"),
  path.join(WEB_ROOT, "src/components/CodeTemplateDetailView.tsx"),
  path.join(WEB_ROOT, "src/components/TemplateInsertModal.tsx"),
  path.join(WEB_ROOT, "src/components/ProblemRelatedTemplatesPanel.tsx"),
  path.join(WEB_ROOT, "src/components/DiscussionsView.tsx"),
  path.join(WEB_ROOT, "src/components/DiscussionDetailView.tsx"),
  path.join(WEB_ROOT, "src/components/ProblemDiscussionPanel.tsx"),
  path.join(WEB_ROOT, "src/components/ModerationLogsDrawer.tsx"),
  path.join(WEB_ROOT, "src/components/ProfileAnalyticsView.tsx"),
  path.join(WEB_ROOT, "src/components/StudentAssignmentsView.tsx"),
  path.join(WEB_ROOT, "src/components/StudentAssignmentDetailView.tsx"),
  path.join(WEB_ROOT, "src/components/StudentContestsView.tsx"),
  path.join(WEB_ROOT, "src/components/StudentContestDetailView.tsx"),
  path.join(WEB_ROOT, "src/components/ContestProblemView.tsx"),
  path.join(WEB_ROOT, "src/components/ContestStandingsView.tsx"),
  path.join(WEB_ROOT, "src/app/page.tsx"),
  path.join(WEB_ROOT, "src/app/login/page.tsx"),
  path.join(WEB_ROOT, "src/app/change-password/page.tsx"),
  path.join(WEB_ROOT, "src/app/403/page.tsx"),
  path.join(WEB_ROOT, "src/app/dashboard/page.tsx"),
  path.join(WEB_ROOT, "src/app/teach/page.tsx"),
  path.join(WEB_ROOT, "src/app/org/page.tsx"),
  path.join(WEB_ROOT, "src/app/org/[section]/page.tsx"),
  path.join(WEB_ROOT, "src/app/admin/page.tsx"),
  path.join(WEB_ROOT, "src/app/admin/[section]/page.tsx"),
  path.join(WEB_ROOT, "src/app/admin/problems/import/page.tsx"),
  path.join(WEB_ROOT, "src/app/admin/problems/[id]/testdata/page.tsx"),
  path.join(WEB_ROOT, "src/app/assignments/page.tsx"),
  path.join(WEB_ROOT, "src/app/assignments/[id]/page.tsx"),
  path.join(WEB_ROOT, "src/app/contests/page.tsx"),
  path.join(WEB_ROOT, "src/app/contests/[id]/page.tsx"),
  path.join(WEB_ROOT, "src/app/contests/[id]/problems/[label]/page.tsx"),
  path.join(WEB_ROOT, "src/app/contests/[id]/standings/page.tsx"),
  path.join(WEB_ROOT, "src/app/problems/page.tsx"),
  path.join(WEB_ROOT, "src/app/problems/[id]/page.tsx"),
  path.join(WEB_ROOT, "src/app/workspace/page.tsx"),
  path.join(WEB_ROOT, "src/app/templates/page.tsx"),
  path.join(WEB_ROOT, "src/app/templates/[id]/page.tsx"),
  path.join(WEB_ROOT, "src/app/discussions/page.tsx"),
  path.join(WEB_ROOT, "src/app/discussions/[id]/page.tsx"),
  path.join(WEB_ROOT, "src/app/profile/[username]/page.tsx"),
  path.join(WEB_ROOT, "src/components/ProblemBankView.tsx"),
  path.join(WEB_ROOT, "src/components/ProblemDetailView.tsx"),
  path.join(WEB_ROOT, "src/components/ProblemStatementPanel.tsx"),
  path.join(WEB_ROOT, "src/components/BilingualOriginalReferencePane.tsx"),
  path.join(WEB_ROOT, "src/components/DataIssueReportModal.tsx"),
  path.join(WEB_ROOT, "src/components/EditProposalModal.tsx"),
  path.join(WEB_ROOT, "src/components/SubmissionStatusPanel.tsx"),
  path.join(WEB_ROOT, "src/components/WorkspaceIdeView.tsx"),
  path.join(WEB_ROOT, "src/components/WorkspaceEditorPane.tsx"),
  path.join(WEB_ROOT, "src/components/CustomRunDrawer.tsx"),
  path.join(WEB_ROOT, "src/components/MonacoCodeEditor.tsx"),
  path.join(WEB_ROOT, "src/components/MarkdownLatexRenderer.tsx"),
  path.join(WEB_ROOT, "src/components/MarkdownLatexEditor.tsx"),
  path.join(WEB_ROOT, "src/app/live/[sessionId]/page.tsx"),
  path.join(WEB_ROOT, "src/app/teach/board/page.tsx"),
  path.join(WEB_ROOT, "src/app/classes/[id]/whiteboard-snapshots/page.tsx"),
  path.join(WEB_ROOT, "src/app/classes/[id]/whiteboard-snapshots/[snapshotId]/page.tsx"),
  path.join(WEB_ROOT, "src/app/teach/[section]/page.tsx"),
  path.join(WEB_ROOT, "src/app/teach/problems/import/page.tsx"),
  path.join(WEB_ROOT, "src/app/teach/problems/[id]/testdata/page.tsx"),
  path.join(WEB_ROOT, "src/app/teach/assignments/page.tsx"),
  path.join(WEB_ROOT, "src/app/teach/assignments/[id]/page.tsx"),
  path.join(WEB_ROOT, "src/app/teach/contests/[id]/page.tsx"),
  path.join(WEB_ROOT, "src/components/TeachClassesView.tsx"),
  path.join(WEB_ROOT, "src/components/TeachAttendanceView.tsx"),
  path.join(WEB_ROOT, "src/components/TeachAssignmentsView.tsx"),
  path.join(WEB_ROOT, "src/components/TeachAssignmentDetailView.tsx"),
  path.join(WEB_ROOT, "src/components/TeachContestsPanel.tsx"),
  path.join(WEB_ROOT, "src/components/TeachContestDetailView.tsx"),
  path.join(WEB_ROOT, "src/components/ProblemManagerView.tsx"),
  path.join(WEB_ROOT, "src/components/ProblemImportView.tsx"),
  path.join(WEB_ROOT, "src/components/ProblemTestdataView.tsx"),
  path.join(WEB_ROOT, "src/components/TestBundlePanel.tsx"),
  path.join(WEB_ROOT, "src/components/TopicTagManager.tsx"),
  path.join(WEB_ROOT, "src/components/PromotionRequestModal.tsx"),
];

const FORBIDDEN_SUBTITLE_CLASSES = /\b(page-subtitle|muted-note|auth-subtitle)\b/;
const TINY_TEXT_CLASS = /(?:^|\s)(?:[a-z0-9-]+:)*!?(?:text-xs|text-\[1[012]px\])(?=$|\s)/;
const MUTED_COLOR_CLASS =
  /(?:ink-secondary|ink-tertiary|text-slate(?:-\d+)?|text-gray(?:-\d+)?|text-zinc(?:-\d+)?)/;
const COMPACT_META_CLASS = /(?:^|\s)(?:apple-tabular|font-mono)(?=$|\s)/;
const SENTENCE_PUNCTUATION_RE = /[。！？，；,.!?：:]/;
const EXPLANATORY_CUE_RE = /(请|提示|说明|注意|点击|输入|可以|即可|支持|用于|帮助|建议|如果|如需|填写)/;

const HUMAN_READABLE_ARIA_ATTRS = new Set([
  "aria-label",
  "aria-description",
  "aria-roledescription",
  "aria-valuetext",
  "aria-placeholder",
]);

const TECHNICAL_ATTR_NAMES = new Set([
  "className",
  "id",
  "href",
  "src",
  "type",
  "name",
  "value",
  "defaultValue",
  "role",
  "key",
  "layoutId",
  "target",
  "rel",
  "autoComplete",
  "inputMode",
  "method",
  "action",
  "encType",
  "accept",
  "htmlFor",
  "form",
  "formAction",
  "formMethod",
  "tabIndex",
  "lang",
  "dir",
  "slot",
  "as",
  "ref",
  "style",
  "suppressHydrationWarning",
  "dangerouslySetInnerHTML",
  "loading",
  "decoding",
  "crossOrigin",
  "referrerPolicy",
  "sandbox",
  "allow",
  "sizes",
  "media",
  "integrity",
  "nonce",
  "pattern",
  "step",
  "min",
  "max",
  "minLength",
  "maxLength",
  "rows",
  "cols",
  "wrap",
  "spellCheck",
  "enterKeyHint",
  "initial",
  "animate",
  "exit",
  "transition",
  "whileTap",
  "whileHover",
  "whileFocus",
  "whileInView",
  "variants",
  "mode",
  "reducedMotion",
  "strokeWidth",
  "strokeLinecap",
  "strokeLinejoin",
  "strokeDasharray",
  "textAnchor",
  "fill",
  "stroke",
  "viewBox",
  "xmlns",
  "d",
  "testIdPrefix",
  "variant",
  "size",
  "tone",
  "icon",
  "path",
  "nextPath",
  "scopeKey",
  "activeFileKey",
  "modelPath",
  "theme",
  "color",
  "align",
  "justify",
  "orientation",
  "placement",
  "side",
  "position",
  "status",
  "state",
]);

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
  "PA",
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
  "KiB",
  "MiB",
  "GiB",
  "API",
  "ID",
]);

export function collectTsxFiles(targetPath) {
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

export function isTechnicalAttr(attrName) {
  if (TECHNICAL_ATTR_NAMES.has(attrName)) {
    return true;
  }
  if (attrName.startsWith("data-")) {
    return true;
  }
  if (/^on[A-Z]/.test(attrName)) {
    return true;
  }
  if (attrName.startsWith("aria-") && !HUMAN_READABLE_ARIA_ATTRS.has(attrName)) {
    return true;
  }
  return false;
}

export function isDisallowedEnglishPhrase(rawText) {
  const cleaned = rawText
    .replace(/Luogu Father/g, " ")
    .replace(/C\+\+/g, " ")
    .replace(/\b[A-Za-z_][A-Za-z0-9_-]*\.(?:cpp|cc|cxx|hpp|h|c|py|java|go)\b/g, " ")
    .replace(
      /\b(?:OI|AC|WA|TLE|MLE|RE|CE|OLE|PE|SE|PA|CF|ICPC|IOI|SPJ|API|ID|ms|KB|MB|GB|KiB|MiB|GiB)\b/g,
      " ",
    )
    .replace(/\b[A-Z]\d{3,5}\b/g, " ")
    .trim();

  if (!cleaned) {
    return false;
  }
  const words = cleaned.match(/[A-Za-z]{3,}/g) ?? [];
  return words.some((word) => !ALLOWED_ENGLISH_TOKENS.has(word));
}

function collectBindingIdentifiers(name, out) {
  if (ts.isIdentifier(name)) {
    out.push(name.text);
  } else if (ts.isObjectBindingPattern(name) || ts.isArrayBindingPattern(name)) {
    for (const element of name.elements) {
      if (ts.isBindingElement(element)) {
        collectBindingIdentifiers(element.name, out);
      }
    }
  }
}

function isScopeContainer(node) {
  return (
    ts.isSourceFile(node) ||
    ts.isBlock(node) ||
    ts.isFunctionDeclaration(node) ||
    ts.isFunctionExpression(node) ||
    ts.isArrowFunction(node) ||
    ts.isMethodDeclaration(node) ||
    ts.isCaseClause(node) ||
    ts.isDefaultClause(node)
  );
}

function populateScopeBindings(scopeNode, scopeMap, scopeStack) {
  const addBinding = (targetMap, name, expr) => {
    const existing = targetMap.get(name);
    if (existing === undefined || existing === null) {
      targetMap.set(name, expr ? [expr] : null);
    } else if (expr) {
      existing.push(expr);
    }
  };

  const findOwningScopeMap = (name) => {
    if (scopeMap.has(name)) {
      return scopeMap;
    }
    for (let i = scopeStack.length - 1; i >= 0; i -= 1) {
      if (scopeStack[i].bindings.has(name)) {
        return scopeStack[i].bindings;
      }
    }
    return null;
  };

  if (
    ts.isFunctionDeclaration(scopeNode) ||
    ts.isFunctionExpression(scopeNode) ||
    ts.isArrowFunction(scopeNode) ||
    ts.isMethodDeclaration(scopeNode)
  ) {
    for (const param of scopeNode.parameters) {
      const ids = [];
      collectBindingIdentifiers(param.name, ids);
      for (const id of ids) {
        scopeMap.set(id, null);
      }
    }
  }

  let statements = null;
  if (ts.isSourceFile(scopeNode) || ts.isBlock(scopeNode)) {
    statements = scopeNode.statements;
  } else if (ts.isCaseClause(scopeNode) || ts.isDefaultClause(scopeNode)) {
    statements = scopeNode.statements;
  }

  if (!statements) {
    return;
  }

  for (const stmt of statements) {
    if (ts.isVariableStatement(stmt)) {
      for (const decl of stmt.declarationList.declarations) {
        if (ts.isIdentifier(decl.name)) {
          addBinding(scopeMap, decl.name.text, decl.initializer ?? null);
        } else {
          const ids = [];
          collectBindingIdentifiers(decl.name, ids);
          for (const id of ids) {
            scopeMap.set(id, null);
          }
        }
      }
    } else if (
      ts.isExpressionStatement(stmt) &&
      ts.isBinaryExpression(stmt.expression) &&
      stmt.expression.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
      ts.isIdentifier(stmt.expression.left)
    ) {
      const targetName = stmt.expression.left.text;
      const owningMap = findOwningScopeMap(targetName);
      if (owningMap) {
        addBinding(owningMap, targetName, stmt.expression.right);
      }
    }
  }
}

function extractStringValues(node, lookupVar = null, visited = new Set()) {
  if (!node) return [];
  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
    return [node.text];
  }
  if (ts.isTemplateExpression(node)) {
    return [
      node.head.text,
      ...node.templateSpans.flatMap((span) => [
        ...extractStringValues(span.expression, lookupVar, visited),
        span.literal.text,
      ]),
    ];
  }
  if (ts.isConditionalExpression(node)) {
    return [
      ...extractStringValues(node.whenTrue, lookupVar, visited),
      ...extractStringValues(node.whenFalse, lookupVar, visited),
    ];
  }
  if (
    ts.isParenthesizedExpression(node) ||
    ts.isAsExpression(node) ||
    ts.isSatisfiesExpression(node) ||
    ts.isNonNullExpression(node) ||
    ts.isTypeAssertionExpression(node)
  ) {
    return extractStringValues(node.expression, lookupVar, visited);
  }
  if (ts.isBinaryExpression(node)) {
    const op = node.operatorToken.kind;
    if (op === ts.SyntaxKind.AmpersandAmpersandToken) {
      return extractStringValues(node.right, lookupVar, visited);
    }
    if (
      op === ts.SyntaxKind.BarBarToken ||
      op === ts.SyntaxKind.QuestionQuestionToken ||
      op === ts.SyntaxKind.PlusToken
    ) {
      return [
        ...extractStringValues(node.left, lookupVar, visited),
        ...extractStringValues(node.right, lookupVar, visited),
      ];
    }
    return [];
  }
  if (ts.isJsxExpression(node) && node.expression) {
    return extractStringValues(node.expression, lookupVar, visited);
  }
  if (ts.isIdentifier(node) && lookupVar) {
    const resolved = lookupVar(node.text);
    if (!resolved || resolved.exprs.length === 0) {
      return [];
    }
    const visitKey = `${resolved.scopeId}:${node.text}`;
    if (visited.has(visitKey)) {
      return [];
    }
    const nextVisited = new Set(visited);
    nextVisited.add(visitKey);
    return resolved.exprs.flatMap((expr) => extractStringValues(expr, lookupVar, nextVisited));
  }
  return [];
}

function getAttrNode(attrs, name, sourceFile) {
  for (const prop of attrs.properties) {
    if (ts.isJsxAttribute(prop) && prop.name.getText(sourceFile) === name) {
      return prop;
    }
  }
  return null;
}

function hasAttr(attrs, name, sourceFile) {
  return getAttrNode(attrs, name, sourceFile) !== null;
}

function getAttrStringValue(attrs, name, sourceFile, lookupVar = null) {
  const prop = getAttrNode(attrs, name, sourceFile);
  if (!prop || !prop.initializer) {
    return "";
  }
  return extractStringValues(prop.initializer, lookupVar).join(" ");
}

function collectDirectStaticText(jsxElement, sourceFile, lookupVar) {
  const chunks = [];
  for (const child of jsxElement.children) {
    if (ts.isJsxText(child)) {
      const trimmed = child.text.replace(/\s+/g, " ").trim();
      if (trimmed) {
        chunks.push(trimmed);
      }
    } else if (ts.isJsxExpression(child)) {
      for (const text of extractStringValues(child, lookupVar)) {
        const trimmed = text.replace(/\s+/g, " ").trim();
        if (trimmed) {
          chunks.push(trimmed);
        }
      }
    } else if (
      ts.isJsxElement(child) &&
      ["span", "strong", "em", "small", "b", "i"].includes(
        child.openingElement.tagName.getText(sourceFile),
      )
    ) {
      const nested = collectDirectStaticText(child, sourceFile, lookupVar);
      if (nested) {
        chunks.push(nested);
      }
    }
  }
  return chunks.join(" ").trim();
}

function isExplanatorySmallMutedDiv(jsxElement, className, sourceFile, lookupVar) {
  const attrs = jsxElement.openingElement.attributes;
  const role = getAttrStringValue(attrs, "role", sourceFile, lookupVar).trim();
  const uiState = getAttrStringValue(attrs, "data-ui-state", sourceFile, lookupVar).trim();
  if (role === "alert" || uiState === "empty" || hasAttr(attrs, "data-ui-meta", sourceFile)) {
    return false;
  }

  const staticText = collectDirectStaticText(jsxElement, sourceFile, lookupVar);
  if (!staticText) {
    return false;
  }

  const compactText = staticText.replace(/[\s·/\-—|•]+/g, "");
  if (!compactText) {
    return false;
  }

  if (SENTENCE_PUNCTUATION_RE.test(staticText) || EXPLANATORY_CUE_RE.test(staticText)) {
    return true;
  }

  if (COMPACT_META_CLASS.test(className) && compactText.length <= 6) {
    return false;
  }

  return compactText.length > 6;
}

export function lintSourceText(content, filePath = "inline.tsx") {
  const rel = path.isAbsolute(filePath) ? path.relative(WEB_ROOT, filePath) : filePath;
  const sourceFile = ts.createSourceFile(
    filePath,
    content,
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX,
  );
  const issues = [];
  const scopeStack = [];
  let nextScopeId = 1;

  const lineOf = (node) =>
    sourceFile.getLineAndCharacterOfPosition(node.getStart(sourceFile)).line + 1;

  const lookupVar = (name) => {
    for (let i = scopeStack.length - 1; i >= 0; i -= 1) {
      const scope = scopeStack[i];
      if (scope.bindings.has(name)) {
        const exprs = scope.bindings.get(name);
        return exprs ? { scopeId: scope.id, exprs } : null;
      }
    }
    return null;
  };

  function visit(node) {
    let pushedScope = false;
    if (isScopeContainer(node)) {
      const scope = { id: nextScopeId++, bindings: new Map() };
      populateScopeBindings(node, scope.bindings, scopeStack);
      scopeStack.push(scope);
      pushedScope = true;
    }

    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      const tagName = node.tagName.getText(sourceFile);
      const className = getAttrStringValue(node.attributes, "className", sourceFile, lookupVar);

      if (className && FORBIDDEN_SUBTITLE_CLASSES.test(className)) {
        issues.push(
          `${rel}:${lineOf(node)} [no-small-explanatory-copy] 禁止使用旧版小字说明类 (${className.trim()})`,
        );
      }

      if (
        (tagName === "p" || tagName === "motion.p") &&
        className &&
        TINY_TEXT_CLASS.test(className) &&
        MUTED_COLOR_CLASS.test(className)
      ) {
        const role = getAttrStringValue(node.attributes, "role", sourceFile, lookupVar).trim();
        const uiState = getAttrStringValue(
          node.attributes,
          "data-ui-state",
          sourceFile,
          lookupVar,
        ).trim();
        if (role !== "alert" && uiState !== "empty" && !hasAttr(node.attributes, "data-ui-meta", sourceFile)) {
          issues.push(
            `${rel}:${lineOf(node)} [no-small-explanatory-copy] 禁止在页面中添加灰色小字解释段落`,
          );
        }
      }

      if (
        (tagName === "div" || tagName === "motion.div") &&
        ts.isJsxOpeningElement(node) &&
        node.parent &&
        ts.isJsxElement(node.parent) &&
        className &&
        TINY_TEXT_CLASS.test(className) &&
        MUTED_COLOR_CLASS.test(className)
      ) {
        if (isExplanatorySmallMutedDiv(node.parent, className, sourceFile, lookupVar)) {
          issues.push(
            `${rel}:${lineOf(node)} [no-small-explanatory-copy] 禁止在页面中添加灰色小字解释区块`,
          );
        }
      }

      for (const prop of node.attributes.properties) {
        if (!ts.isJsxAttribute(prop) || !prop.initializer) continue;
        const attrName = prop.name.getText(sourceFile);
        if (isTechnicalAttr(attrName)) continue;
        for (const text of extractStringValues(prop.initializer, lookupVar)) {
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

    if (
      ts.isJsxExpression(node) &&
      node.parent &&
      (ts.isJsxElement(node.parent) || ts.isJsxFragment(node.parent))
    ) {
      for (const text of extractStringValues(node, lookupVar)) {
        const candidate = text.trim();
        if (candidate && isDisallowedEnglishPhrase(candidate)) {
          issues.push(
            `${rel}:${lineOf(node)} [no-leaked-english-ui] 界面文本包含未汉化英文: "${candidate}"`,
          );
        }
      }
    }

    ts.forEachChild(node, visit);

    if (pushedScope) {
      scopeStack.pop();
    }
  }

  visit(sourceFile);
  return issues;
}

export function lintFile(filePath) {
  const content = fs.readFileSync(filePath, "utf8");
  return lintSourceText(content, filePath);
}

function runCli(argv) {
  const targetArgs = argv.slice(2);
  const targets =
    targetArgs.length > 0 ? targetArgs.map((p) => path.resolve(process.cwd(), p)) : SCAN_TARGETS;
  const files = targets.flatMap(collectTsxFiles);
  const allIssues = files.flatMap(lintFile);

  if (allIssues.length > 0) {
    console.error("UI Linter 检查未通过:\n" + allIssues.map((i) => `  - ${i}`).join("\n"));
    process.exit(1);
  }

  console.log(`lint:ui 通过 (${files.length} 个已迁移组件与页面文件，零冗余小字、零未汉化英文 UI)`);
}

if (process.argv[1] && import.meta.url === pathToFileURL(path.resolve(process.argv[1])).href) {
  runCli(process.argv);
}
