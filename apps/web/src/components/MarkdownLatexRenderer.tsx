"use client";

import ReactMarkdown from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";

import {
  KATEX_OPTIONS,
  rehypeSanitizeUrls,
  sanitizeMarkdownUrl,
} from "@/lib/markdown-security";

interface MarkdownLatexRendererProps {
  content: string;
  className?: string;
  emptyText?: string;
}

export function MarkdownLatexRenderer({
  content,
  className,
  emptyText,
}: MarkdownLatexRendererProps) {
  if (!content.trim()) {
    return emptyText ? <p className="muted-note">{emptyText}</p> : null;
  }

  return (
    <div className={className ? `md-content ${className}` : "md-content"}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[
          [rehypeKatex, KATEX_OPTIONS],
          rehypeSanitizeUrls,
          [rehypeHighlight, { detect: false, ignoreMissing: true }],
        ]}
        urlTransform={sanitizeMarkdownUrl}
        components={{
          a: ({ href, children, ...props }) => {
            const safeHref = sanitizeMarkdownUrl(href);
            if (!safeHref) {
              return <span className="md-blocked-link">{children}</span>;
            }
            const external = /^https?:\/\//i.test(safeHref);
            return (
              <a
                {...props}
                href={safeHref}
                target={external ? "_blank" : undefined}
                rel={external ? "noopener noreferrer nofollow" : undefined}
              >
                {children}
              </a>
            );
          },
          img: ({ src, alt, ...props }) => {
            const safeSrc = typeof src === "string" ? sanitizeMarkdownUrl(src) : "";
            if (!safeSrc) {
              return null;
            }
            return (
              <img
                {...props}
                src={safeSrc}
                alt={alt ?? ""}
                loading="lazy"
                className="md-img"
              />
            );
          },
        }}
      >
        {content}
      </ReactMarkdown>
    </div>
  );
}
