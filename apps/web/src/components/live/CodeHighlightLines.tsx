"use client";

import { useMemo } from "react";

import {
  buildPreviewLines,
  indexClampedAnnotations,
  tokenizeCodePreviewLine,
  type LiveAnnotation,
} from "@/lib/live-session-domain";

export interface CodeHighlightLinesProps {
  code: string;
  language: string;
  maxLines?: number;
  showLineNumbers?: boolean;
  annotations?: readonly LiveAnnotation[];
}

export function CodeHighlightLines({
  code,
  language,
  maxLines,
  showLineNumbers = false,
  annotations = [],
}: CodeHighlightLinesProps) {
  const lines = useMemo(
    () => (maxLines ? buildPreviewLines(code, maxLines) : code.split(/\r?\n/)),
    [code, maxLines],
  );

  const { annotationsByLine, annotationsEndingAt } = useMemo(
    () => indexClampedAnnotations(annotations, lines.length),
    [annotations, lines.length],
  );

  return (
    <>
      {lines.map((line, index) => {
        const lineNumber = index + 1;
        const lineAnns = annotationsByLine.get(lineNumber) ?? [];
        const endAnns = annotationsEndingAt.get(lineNumber) ?? [];
        const primaryColor = lineAnns[0]?.color;
        const tokens = tokenizeCodePreviewLine(line, language);
        return (
          <div key={lineNumber}>
            <div className={`tb-code-line${primaryColor ? ` anno-${primaryColor}` : ""}`}>
              {showLineNumbers ? <span className="tb-code-ln">{lineNumber}</span> : null}
              <span className="tb-code-text">
                {tokens.map((tok, tokIdx) =>
                  tok.kind === "plain" ? (
                    <span key={tokIdx}>{tok.text}</span>
                  ) : (
                    <span key={tokIdx} className={`tb-tok-${tok.kind}`}>
                      {tok.text}
                    </span>
                  ),
                )}
              </span>
            </div>
            {showLineNumbers && endAnns.length > 0
              ? endAnns.map((ann) => (
                  <div
                    key={ann.id}
                    className={`tb-anno-inline anno-${ann.color}`}
                    data-testid={`stage-annotation-${ann.id}`}
                  >
                    <strong>
                      L{ann.line}
                      {ann.end_line > ann.line ? `–${ann.end_line}` : ""}
                      {ann.author_name ? ` · ${ann.author_name}` : ""}:
                    </strong>{" "}
                    {ann.message}
                  </div>
                ))
              : null}
          </div>
        );
      })}
    </>
  );
}
