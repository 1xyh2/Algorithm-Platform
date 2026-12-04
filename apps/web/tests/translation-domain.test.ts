import assert from "node:assert/strict";
import test from "node:test";

import {
  findChineseStatement,
  findOriginalStatement,
  hasDualBilingualStatements,
  hasForeignOriginal,
  isActiveTranslationStatus,
  resolveDefaultStatementLang,
  translationStatusBadgeClass,
} from "../src/lib/translation-domain.ts";

test("foreign-original problems default to zh when a Chinese translation exists", () => {
  const bilingual = [
    { lang: "en", is_original: true },
    { lang: "zh", is_original: false },
  ];
  assert.equal(hasForeignOriginal(bilingual), true);
  assert.equal(hasDualBilingualStatements(bilingual), true);
  assert.equal(resolveDefaultStatementLang(bilingual), "zh");
  assert.equal(findOriginalStatement(bilingual)?.lang, "en");
  assert.equal(findChineseStatement(bilingual)?.lang, "zh");

  const foreignOnly = [{ lang: "ja", is_original: true }];
  assert.equal(hasForeignOriginal(foreignOnly), true);
  assert.equal(hasDualBilingualStatements(foreignOnly), false);
  assert.equal(resolveDefaultStatementLang(foreignOnly), "ja");

  const chineseOriginal = [
    { lang: "zh", is_original: true },
    { lang: "en", is_original: false },
  ];
  assert.equal(hasForeignOriginal(chineseOriginal), false);
  assert.equal(hasDualBilingualStatements(chineseOriginal), false);
  assert.equal(resolveDefaultStatementLang(chineseOriginal), "zh");
});

test("translation status helpers classify active states and badge styles", () => {
  assert.equal(isActiveTranslationStatus("queued"), true);
  assert.equal(isActiveTranslationStatus("running"), true);
  assert.equal(isActiveTranslationStatus("idle"), false);
  assert.equal(isActiveTranslationStatus("succeeded"), false);
  assert.equal(isActiveTranslationStatus("warning_draft"), false);
  assert.equal(isActiveTranslationStatus("failed"), false);

  assert.equal(translationStatusBadgeClass("succeeded"), "badge badge-success");
  assert.equal(translationStatusBadgeClass("warning_draft"), "badge badge-warning");
  assert.equal(translationStatusBadgeClass("failed"), "badge badge-danger");
  assert.equal(translationStatusBadgeClass("running"), "badge badge-accent");
});
