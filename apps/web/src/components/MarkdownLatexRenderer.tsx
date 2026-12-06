"use client";

import ReactMarkdown from "react-markdown";
import rehypeHighlight from "rehype-highlight";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";

import {
  KATEX_OPTIONS,
  rehypeSanitizeUrls,
  sanitizeMarkdownImageUrl,
  sanitizeMarkdownUrl,
} from "@/lib/markdown-security";

interface MarkdownLatexRendererProps {
  content: string;
  className?: string;
  emptyText?: string;
  allowExternalImages?: boolean;
}

export function MarkdownLatexRenderer({
  content,
  className,
  emptyText,
  allowExternalImages = true,
}: MarkdownLatexRendererProps) {
  if (!content.trim()) {
    return emptyText ? <p className="muted-note">{emptyText}</p> : null;
  }

  return (
    <div className={className ? `md-content markdown-body ${className}` : "md-content markdown-body"}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[
          [rehypeKatex, KATEX_OPTIONS],
          [rehypeSanitizeUrls, { allowExternalImages }],
          [rehypeHighlight, { detect: false, ignoreMissing: true }],
        ]}
        urlTransform={(url, key) =>
          key === "src"
            ? sanitizeMarkdownImageUrl(url, allowExternalImages)
            : sanitizeMarkdownUrl(url)
        }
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
            const safeSrc =
              typeof src === "string"
                ? sanitizeMarkdownImageUrl(src, allowExternalImages)
                : "";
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
