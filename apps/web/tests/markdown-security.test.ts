import assert from "node:assert/strict";
import test from "node:test";

import {
  isPlatformAssetImageUrl,
  isSafeMarkdownUrl,
  renderSafeMarkdownToHtml,
  sanitizeMarkdownImageUrl,
  sanitizeMarkdownUrl,
} from "../src/lib/markdown-security.ts";

test("isSafeMarkdownUrl allows http, https, mailto, and safe relative paths only", () => {
  const allowed = [
    "https://codeforces.com/problemset/problem/1000/A",
    "http://example.com/problem",
    "mailto:coach@example.org",
    "/api/v1/assets/11111111-2222-4333-8444-555555555555",
    "/problems/P1001",
    "/guide.md",
    "./guide.md",
    "./figure.png",
    "../img.png",
    "assets/pic.png",
    "#constraints",
    "?lang=en",
  ];
  for (const url of allowed) {
    assert.equal(isSafeMarkdownUrl(url), true, `expected safe URL: ${url}`);
    assert.equal(sanitizeMarkdownUrl(url), url);
  }
});

test("isSafeMarkdownUrl blocks javascript, data, vbscript, protocol-relative, and obfuscated URLs", () => {
  const blocked = [
    "",
    "   ",
    "javascript:alert(1)",
    "JAVASCRIPT:alert(1)",
    "java\tscript:alert(1)",
    "java\nscript:alert(1)",
    "\tjavascript:alert(1)",
    "javascript :alert(1)",
    "data:text/html,<script>alert(1)</script>",
    "data:image/svg+xml;base64,PHN2Zz4=",
    "vbscript:msgbox(1)",
    "file:///etc/passwd",
    "ftp://example.com/archive.zip",
    "http:evil.com",
    "custom-scheme:payload",
    "//evil.com/payload.js",
    "//evil.com/x",
    "/\\evil.com",
    "./sub\\img.png",
  ];
  for (const url of blocked) {
    assert.equal(isSafeMarkdownUrl(url), false, `expected blocked URL: ${JSON.stringify(url)}`);
    assert.equal(sanitizeMarkdownUrl(url), "");
  }
});

test("renderSafeMarkdownToHtml strips raw HTML scripts/handlers and blocks javascript/data links", () => {
  const malicious = [
    "<script>window.__xss=1</script>",
    '<img src="x" onerror="window.__xss=2" />',
    '<iframe src="https://evil.com"></iframe>',
    "[click bad](javascript:alert(1))",
    "![bad img](data:text/html,<script>alert(1)</script>)",
    "$\\href{javascript:alert(1)}{evil-math}$",
  ].join("\n\n");

  const html = renderSafeMarkdownToHtml(malicious);

  assert.equal(html.includes("<script"), false, `unexpected <script> in output: ${html}`);
  assert.equal(html.includes("<iframe"), false, `unexpected <iframe> in output: ${html}`);
  assert.equal(/onerror\s*=/i.test(html), false, `unexpected onerror handler in output: ${html}`);
  assert.equal(/href\s*=\s*["']\s*javascript:/i.test(html), false, `unexpected javascript href: ${html}`);
  assert.equal(/src\s*=\s*["']\s*data:/i.test(html), false, `unexpected data img src: ${html}`);
  assert.equal(html.includes("evil-math") && /<a[^>]*javascript:/i.test(html), false);
});

test("renderSafeMarkdownToHtml renders valid KaTeX math, safe asset images, and highlighted code fences", () => {
  const safe = [
    "Given $a^2 + b^2 = c^2$ and:",
    "",
    "$$\\sum_{i=1}^{n} i = \\frac{n(n+1)}{2}$$",
    "",
    "![diagram](/api/v1/assets/11111111-2222-4333-8444-555555555555)",
    "",
    "![ref-diagram][fig]",
    "",
    '[fig]: /api/v1/assets/22222222-3333-4444-8555-666666666666 "Ref Title"',
    "",
    "![relative figure](./figure.png)",
    "",
    "[Local Guide](./guide.md) and [Root Guide](/guide.md)",
    "",
    "```cpp",
    "int main() { return 0; }",
    "```",
  ].join("\n");

  const html = renderSafeMarkdownToHtml(safe);
  assert.equal(html.includes('class="katex"'), true, `expected KaTeX markup in: ${html}`);
  assert.equal(
    html.includes('src="/api/v1/assets/11111111-2222-4333-8444-555555555555"'),
    true,
    `expected safe asset img in: ${html}`,
  );
  assert.equal(
    html.includes('src="/api/v1/assets/22222222-3333-4444-8555-666666666666"'),
    true,
    `expected reference-style asset img in: ${html}`,
  );
  assert.equal(html.includes('src="./figure.png"'), true, `expected relative img in: ${html}`);
  assert.equal(html.includes('href="./guide.md"'), true, `expected relative link in: ${html}`);
  assert.equal(html.includes('href="/guide.md"'), true, `expected root-relative link in: ${html}`);
  assert.equal(html.includes("hljs"), true, `expected highlighted code block in: ${html}`);
});

test("UGC mode (allowExternalImages=false) blocks external/relative images while preserving /api/v1/assets/{uuid}", () => {
  const validAsset = "/api/v1/assets/11111111-2222-4333-8444-555555555555";
  assert.equal(isPlatformAssetImageUrl(validAsset), true);
  assert.equal(isPlatformAssetImageUrl("https://evil.example/tracker.png"), false);
  assert.equal(isPlatformAssetImageUrl("./local.png"), false);

  assert.equal(sanitizeMarkdownImageUrl(validAsset, false), validAsset);
  assert.equal(sanitizeMarkdownImageUrl("https://evil.example/tracker.png", false), "");
  assert.equal(sanitizeMarkdownImageUrl("http://cdn.example/pic.jpg", false), "");
  assert.equal(sanitizeMarkdownImageUrl("./figure.png", false), "");
  assert.equal(sanitizeMarkdownImageUrl("https://cdn.example/pic.jpg", true), "https://cdn.example/pic.jpg");

  const ugcMarkdown = [
    `![allowed](${validAsset})`,
    "",
    "![allowed-ref][good-ref]",
    "",
    "![good-ref][]",
    "",
    "![good-ref]",
    "",
    "![blocked-https](https://evil.example/pixel.png)",
    "",
    "![blocked-ref][evil-ref]",
    "",
    "![evil-ref][]",
    "",
    "![evil-ref]",
    "",
    "![blocked-bypass][evil-ref](after)",
    "",
    "[![nested-blocked][evil-ref]][safe-link]",
    "",
    "![blocked-rel](./figure.png)",
    "",
    "<custom-el attr=1>custom-text</custom-el>",
    "",
    "[safe external link](https://oi-wiki.org/)",
    "",
    `[good-ref]: ${validAsset}`,
    "[evil-ref]: https://evil.example/ref-tracker.png",
    "[safe-link]: https://oi-wiki.org/",
  ].join("\n");

  const ugcHtml = renderSafeMarkdownToHtml(ugcMarkdown, { allowExternalImages: false });
  assert.equal(ugcHtml.includes(`src="${validAsset}"`), true, `expected platform asset img: ${ugcHtml}`);
  assert.equal(
    (ugcHtml.match(new RegExp(`src="${validAsset.replaceAll("/", "\\/")}"`, "g")) ?? []).length,
    4,
    `expected 4 platform asset images rendered: ${ugcHtml}`,
  );
  assert.equal(ugcHtml.includes("evil.example"), false, `external img must be stripped: ${ugcHtml}`);
  assert.equal(ugcHtml.includes("./figure.png"), false, `relative img must be stripped: ${ugcHtml}`);
  assert.equal(ugcHtml.includes("<custom-el"), false, `custom HTML tag must be stripped: ${ugcHtml}`);
  assert.equal(ugcHtml.includes('href="https://oi-wiki.org/"'), true, `safe external link must remain: ${ugcHtml}`);
});
