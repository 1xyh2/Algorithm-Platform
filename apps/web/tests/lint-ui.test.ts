import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import { SCAN_TARGETS, collectTsxFiles, lintSourceText } from "../scripts/lint-ui.mjs";

const WEB_ROOT = path.resolve(import.meta.dirname, "..");
const LINT_SCRIPT = path.join(WEB_ROOT, "scripts/lint-ui.mjs");
const LOGIN_FORM_PATH = path.join(WEB_ROOT, "src/components/LoginForm.tsx");

function runLintCli(args: string[]) {
  return spawnSync(process.execPath, [LINT_SCRIPT, ...args], {
    cwd: WEB_ROOT,
    encoding: "utf8",
  });
}

test("lint:ui passes on valid Chinese UI with OI tokens, technical props, and compact metadata", () => {
  const validTsx = `
    export function SampleView({ busy, count, ts, item }: { busy: boolean; count: number; ts: string; item: { detail: string } }) {
      const actionLabel = busy ? "正在提交..." : "提交代码";
      const scopeKey = "platform-scope";
      return (
        <section key={scopeKey} data-testid="sample-view" aria-hidden="false">
          <div className="text-[11px] font-medium text-[var(--apple-ink-secondary)]">已通过 AC</div>
          <div className="apple-tabular font-mono text-[12px] text-[var(--apple-ink-secondary)]">截止 {ts}</div>
          <div className="text-[11px] text-[var(--apple-ink-secondary)]">{item.detail}</div>
          <div className="text-xs text-gray-500" data-ui-meta>紧凑元信息说明标签</div>
          <div className="text-xs text-gray-500" data-ui-state="empty">暂无待完成作业，请先进入题库</div>
          <div className="text-xs text-gray-500" role="alert">提交失败，请稍后重试</div>
          <input
            id="username"
            name="username"
            type="text"
            autoComplete="username"
            inputMode="numeric"
            placeholder="请输入 P1001 测试用例"
          />
          <button type="submit" aria-label="Luogu Father OI 提交">
            {actionLabel} · {count} ms · C++ / Python / Java / TLE / WA / PA
          </button>
          <span>编译入口：Main.java · main.cpp · solution.py · main.go · helper.c</span>
        </section>
      );
    }
  `;

  assert.deepEqual(lintSourceText(validTsx, "sample.tsx"), []);
});

test("lint:ui allows technical source filenames in Chinese UI without weakening English prose detection", () => {
  const cleanChineseFilenames = `
    export function C() {
      return (
        <div>
          <span>编译入口：Main.java</span>
          <span>默认文件：main.cpp / main.py / solution.c / entry.go</span>
        </div>
      );
    }
  `;
  const leakedEnglishWithFilename = `
    export function C() {
      return <span>Compiled as Main.java</span>;
    }
  `;
  const leakedEnglishAroundCpp = `
    export function C() {
      return <span>Open main.cpp to edit</span>;
    }
  `;

  assert.deepEqual(lintSourceText(cleanChineseFilenames, "filenames-ok.tsx"), []);
  assert.ok(
    lintSourceText(leakedEnglishWithFilename, "compiled-as.tsx").some((i) =>
      i.includes("[no-leaked-english-ui]"),
    ),
  );
  assert.ok(
    lintSourceText(leakedEnglishAroundCpp, "open-cpp.tsx").some((i) =>
      i.includes("[no-leaked-english-ui]"),
    ),
  );
});

test("lint:ui catches dynamic and conditional English UI strings inside JSX expressions", () => {
  const conditionalAnd = `
    export function C({ show }: { show: boolean }) {
      return <button>{show && "Submit"}</button>;
    }
  `;
  const ternary = `
    export function C({ busy }: { busy: boolean }) {
      return <button>{busy ? "Saving..." : "Save"}</button>;
    }
  `;
  const literalExpr = `
    export function C() {
      return <button>{"Cancel"}</button>;
    }
  `;
  const templateExpr = `
    export function C({ n }: { n: number }) {
      return <span>{\`Total \${n} items\`}</span>;
    }
  `;
  const nullishExpr = `
    export function C({ label }: { label?: string }) {
      return <span>{label ?? "Pending"}</span>;
    }
  `;

  for (const [name, code] of [
    ["conditional &&", conditionalAnd],
    ["ternary", ternary],
    ["literal expr", literalExpr],
    ["template expr", templateExpr],
    ["nullish expr", nullishExpr],
  ] as const) {
    const issues = lintSourceText(code, `${name}.tsx`);
    assert.ok(
      issues.some((i) => i.includes("[no-leaked-english-ui]")),
      `expected [no-leaked-english-ui] for ${name}, got: ${JSON.stringify(issues)}`,
    );
  }
});

test("lint:ui catches local const/let English UI variables referenced in JSX children and visible props", () => {
  const constInChild = `
    export function C() {
      const btnLabel = "Submit";
      return <button>{btnLabel}</button>;
    }
  `;
  const letInChild = `
    export function C({ flag }: { flag: boolean }) {
      let label = "提交";
      if (flag) {
        label = "Retry";
      }
      return <button>{label}</button>;
    }
  `;
  const constInProp = `
    export function C() {
      const tip = "Enter username";
      return <input placeholder={tip} />;
    }
  `;
  const shadowedParam = `
    const label = "Submit";
    export function C({ items }: { items: Array<{ label: string }> }) {
      return <div>{items.map(({ label }) => <span key={label}>{label}</span>)}</div>;
    }
  `;

  assert.ok(
    lintSourceText(constInChild, "const-child.tsx").some((i) =>
      i.includes("[no-leaked-english-ui]"),
    ),
  );
  assert.ok(
    lintSourceText(letInChild, "let-child.tsx").some((i) => i.includes("[no-leaked-english-ui]")),
  );
  assert.ok(
    lintSourceText(constInProp, "const-prop.tsx").some((i) => i.includes("[no-leaked-english-ui]")),
  );
  assert.deepEqual(lintSourceText(shadowedParam, "shadowed.tsx"), []);
});

test("lint:ui resolves lexical scope shadowing across inner blocks, loops, and assignments", () => {
  const outerAliasCapturedEnglish = `
    export function C({ flag }: { flag: boolean }) {
      const label = "Submit";
      const alias = label;
      if (flag) {
        const label = "提交";
        return <button>{alias}</button>;
      }
      return null;
    }
  `;
  const outerAliasCapturedChinese = `
    export function C({ flag }: { flag: boolean }) {
      const label = "提交";
      const alias = label;
      if (flag) {
        const label = "Submit";
        return <button>{alias}</button>;
      }
      return null;
    }
  `;
  const innerConstAssignedToOuterLet = `
    export function C({ flag }: { flag: boolean }) {
      const value = "提交";
      let label = "确定";
      if (flag) {
        const value = "Retry";
        label = value;
      }
      return <button>{label}</button>;
    }
  `;
  const forOfShadowsOuterEnglish = `
    export function C({ items }: { items: string[] }) {
      const label = "Submit";
      const rows = [];
      for (const label of items) {
        rows.push(<span key={label}>{label}</span>);
      }
      return <div>{rows}</div>;
    }
  `;
  const bracelessIfAssignment = `
    export function C({ flag }: { flag: boolean }) {
      let label = "提交";
      if (flag) label = "Cancel";
      return <button>{label}</button>;
    }
  `;

  assert.ok(
    lintSourceText(outerAliasCapturedEnglish, "outer-alias-leaks.tsx").some((i) =>
      i.includes("[no-leaked-english-ui]"),
    ),
  );
  assert.deepEqual(lintSourceText(outerAliasCapturedChinese, "outer-alias-clean.tsx"), []);
  assert.ok(
    lintSourceText(innerConstAssignedToOuterLet, "inner-const-reassigned.tsx").some((i) =>
      i.includes("[no-leaked-english-ui]"),
    ),
  );
  assert.deepEqual(lintSourceText(forOfShadowsOuterEnglish, "for-of-shadow.tsx"), []);
  assert.ok(
    lintSourceText(bracelessIfAssignment, "braceless-if.tsx").some((i) =>
      i.includes("[no-leaked-english-ui]"),
    ),
  );
});

test("lint:ui default SCAN_TARGETS enforces full repo-wide apps/web/src coverage", () => {
  assert.deepEqual(SCAN_TARGETS, [path.join(WEB_ROOT, "src")]);
  const files = SCAN_TARGETS.flatMap(collectTsxFiles);
  assert.ok(files.length >= 114, `expected at least 114 TSX files, got ${files.length}`);
  assert.ok(files.some((f) => f.endsWith(path.join("src", "app", "layout.tsx"))));
});

test("lint:ui catches muted small-print explanatory div and p blocks", () => {
  const cases = [
    `<div className="text-xs text-gray-500">输入账号密码即可登录系统</div>`,
    `<div className="text-[12px] text-[var(--apple-ink-secondary)]">首次登录后需要立即修改密码</div>`,
    `<div className="text-[11px] text-slate-500">提示：请联系老师获取账号</div>`,
    `<div className="text-[10px] text-zinc-400">{"输入账号密码即可登录系统"}</div>`,
    `<p className="text-[12px] text-[var(--apple-ink-secondary)]">这里是灰色小字解释段落</p>`,
  ];

  for (const snippet of cases) {
    const code = `export function C() { return (${snippet}); }`;
    const issues = lintSourceText(code, "small-copy.tsx");
    assert.ok(
      issues.some((i) => i.includes("[no-small-explanatory-copy]")),
      `expected [no-small-explanatory-copy] for ${snippet}, got: ${JSON.stringify(issues)}`,
    );
  }
});

test("lint:ui CLI passes on real codebase and rejects negative probes on temp copies of LoginForm.tsx", () => {
  const realRun = runLintCli([]);
  assert.equal(realRun.status, 0, `expected exit 0 on codebase, stderr: ${realRun.stderr}`);

  const baseLogin = fs.readFileSync(LOGIN_FORM_PATH, "utf8");
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "lint-ui-probe-"));
  try {
    const probe1 = path.join(tmpDir, "LoginForm-cond.tsx");
    fs.writeFileSync(
      probe1,
      baseLogin.replace(
        "<span>{submitting ? \"正在登录...\" : \"登录\"}</span>",
        "<span>{true && \"Submit\"}</span>",
      ),
      "utf8",
    );
    const res1 = runLintCli([probe1]);
    assert.equal(res1.status, 1, `expected exit 1 for {true && "Submit"}, stdout: ${res1.stdout}`);
    assert.match(res1.stderr, /\[no-leaked-english-ui\]/);

    const probe2 = path.join(tmpDir, "LoginForm-var.tsx");
    fs.writeFileSync(
      probe2,
      baseLogin.replace(
        "const [error, setError] = useState<string | null>(null);",
        "const [error, setError] = useState<string | null>(null);\n  const label = \"Submit\";",
      ).replace(
        "<span>{submitting ? \"正在登录...\" : \"登录\"}</span>",
        "<span>{label}</span>",
      ),
      "utf8",
    );
    const res2 = runLintCli([probe2]);
    assert.equal(res2.status, 1, `expected exit 1 for const label = "Submit", stdout: ${res2.stdout}`);
    assert.match(res2.stderr, /\[no-leaked-english-ui\]/);

    const probe3 = path.join(tmpDir, "LoginForm-div.tsx");
    fs.writeFileSync(
      probe3,
      baseLogin.replace(
        "<h1 className=\"apple-display text-[34px] font-semibold text-[var(--apple-ink)]\">登录</h1>",
        "<h1 className=\"apple-display text-[34px] font-semibold text-[var(--apple-ink)]\">登录</h1>\n            <div className=\"text-xs text-gray-500\">输入账号密码即可登录系统</div>",
      ),
      "utf8",
    );
    const res3 = runLintCli([probe3]);
    assert.equal(res3.status, 1, `expected exit 1 for muted helper <div>, stdout: ${res3.stdout}`);
    assert.match(res3.stderr, /\[no-small-explanatory-copy\]/);
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true });
  }
});
