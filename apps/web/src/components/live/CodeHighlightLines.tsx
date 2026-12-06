"use client";

import { useMemo } from "react";

import {
  buildPreviewLines,
  indexClampedAnnotations,
  tokenizeCodePreviewLine,
  type CodeTokenKind,
  type LiveAnnotation,
} from "@/lib/live-session-domain";
import type { AnnotationColor } from "@/lib/workspace-seams";

export interface CodeHighlightLinesProps {
  code: string;
  language: string;
  maxLines?: number;
  showLineNumbers?: boolean;
  annotations?: readonly LiveAnnotation[];
}

const TOKEN_CLASSES: Record<Exclude<CodeTokenKind, "plain">, string> = {
  kw: "text-purple-400",
  type: "text-sky-400",
  num: "text-orange-400",
  str: "text-emerald-400",
  com: "italic text-slate-500",
  fn: "text-blue-400",
};

const LINE_ANNO_CLASSES: Record<AnnotationColor, string> = {
  amber: "bg-amber-500/15 border-l-amber-400",
  red: "bg-red-500/15 border-l-red-400",
  blue: "bg-blue-500/15 border-l-blue-400",
  green: "bg-green-500/15 border-l-green-400",
  purple: "bg-purple-500/15 border-l-purple-400",
  rose: "bg-rose-500/15 border-l-rose-400",
  sky: "bg-sky-500/15 border-l-sky-400",
  emerald: "bg-emerald-500/15 border-l-emerald-400",
};

const INLINE_ANNO_CLASSES: Record<AnnotationColor, string> = {
  amber: "border-amber-500/50 bg-amber-950/80 text-amber-200",
  red: "border-red-500/50 bg-red-950/80 text-red-200",
  blue: "border-blue-500/50 bg-blue-950/80 text-blue-200",
  green: "border-green-500/50 bg-green-950/80 text-green-200",
  purple: "border-purple-500/50 bg-purple-950/80 text-purple-200",
  rose: "border-rose-500/50 bg-rose-950/80 text-rose-200",
  sky: "border-sky-500/50 bg-sky-950/80 text-sky-200",
  emerald: "border-emerald-500/50 bg-emerald-950/80 text-emerald-200",
};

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
            <div
              className={`flex min-h-[19px] items-start border-l-[3px] pr-2 ${
                primaryColor ? LINE_ANNO_CLASSES[primaryColor] : "border-l-transparent"
              }`}
            >
              {showLineNumbers ? (
                <span className="apple-tabular w-10 shrink-0 select-none pr-3 text-right text-slate-500">
                  {lineNumber}
                </span>
              ) : null}
              <span className="flex-1 whitespace-pre">
                {tokens.map((tok, tokIdx) =>
                  tok.kind === "plain" ? (
                    <span key={tokIdx}>{tok.text}</span>
                  ) : (
                    <span key={tokIdx} className={TOKEN_CLASSES[tok.kind]}>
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
                    className={`my-1 mr-3 ml-10 rounded-lg border px-2.5 py-1.5 font-sans text-[12px] leading-snug ${INLINE_ANNO_CLASSES[ann.color]}`}
                    data-testid={`stage-annotation-${ann.id}`}
                  >
                    <strong className="font-semibold">
                      第 {ann.line}
                      {ann.end_line > ann.line ? `–${ann.end_line}` : ""} 行
                      {ann.author_name ? ` · ${ann.author_name}` : ""}：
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
