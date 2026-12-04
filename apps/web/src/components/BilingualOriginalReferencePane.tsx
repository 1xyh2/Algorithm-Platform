"use client";

import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { formatLanguageName } from "@/lib/translation-domain";
import type { ProblemStatementPayload } from "@/lib/types";

interface BilingualOriginalReferencePaneProps {
  statement: ProblemStatementPayload;
}

export function BilingualOriginalReferencePane({
  statement,
}: BilingualOriginalReferencePaneProps) {
  return (
    <aside
      className="bilingual-original-pane"
      aria-label="Original statement reference"
      data-testid="original-statement-reference"
    >
      <div className="card-header-row" style={{ marginBottom: 4 }}>
        <strong style={{ fontSize: 13.5 }}>
          原题面对照 / Original Reference ({formatLanguageName(statement.lang)})
        </strong>
        <span className="badge">Authoritative Original</span>
      </div>

      <div className="bilingual-original-section">
        <div className="bilingual-original-heading">Title</div>
        <div style={{ fontWeight: 700, fontSize: 15 }}>{statement.title || "—"}</div>
      </div>

      <div className="bilingual-original-section">
        <div className="bilingual-original-heading">Description</div>
        <MarkdownLatexRenderer
          content={statement.description_md}
          emptyText="No description."
        />
      </div>

      {statement.input_format_md.trim() ? (
        <div className="bilingual-original-section">
          <div className="bilingual-original-heading">Input Format</div>
          <MarkdownLatexRenderer content={statement.input_format_md} />
        </div>
      ) : null}

      {statement.output_format_md.trim() ? (
        <div className="bilingual-original-section">
          <div className="bilingual-original-heading">Output Format</div>
          <MarkdownLatexRenderer content={statement.output_format_md} />
        </div>
      ) : null}

      {statement.constraints_and_hints_md.trim() ? (
        <div className="bilingual-original-section">
          <div className="bilingual-original-heading">Constraints &amp; Hints</div>
          <MarkdownLatexRenderer content={statement.constraints_and_hints_md} />
        </div>
      ) : null}

      {statement.samples.length > 0 ? (
        <div className="bilingual-original-section">
          <div className="bilingual-original-heading">Samples (Frozen I/O)</div>
          <div className="section-stack" style={{ gap: 8 }}>
            {statement.samples.map((sample, idx) => (
              <div key={idx} className="sample-block">
                <div className="muted-note" style={{ fontWeight: 700, marginBottom: 4 }}>
                  Sample #{idx + 1}
                </div>
                <pre className="sample-pre mono" style={{ padding: "4px 6px" }}>
                  {`In:\n${sample.input}\nOut:\n${sample.output}`}
                </pre>
                {sample.explanation && sample.explanation.trim() ? (
                  <div className="sample-explanation">
                    <MarkdownLatexRenderer content={sample.explanation} />
                  </div>
                ) : null}
              </div>
            ))}
          </div>
        </div>
      ) : null}
    </aside>
  );
}
