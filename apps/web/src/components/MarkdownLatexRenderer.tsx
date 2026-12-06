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

const MARKDOWN_APPLE_CLASSES = [
  "md-content",
  "markdown-body",
  "text-[14.5px]",
  "leading-[1.78]",
  "text-[var(--apple-ink)]",
  "[&_h1]:text-[1.35em] [&_h1]:font-semibold [&_h1]:tracking-tight [&_h1]:text-[var(--apple-ink)]",
  "[&_h2]:text-[1.18em] [&_h2]:font-semibold [&_h2]:tracking-tight [&_h2]:text-[var(--apple-ink)]",
  "[&_h3]:text-[1.06em] [&_h3]:font-semibold [&_h3]:text-[var(--apple-ink)]",
  "[&_h4]:font-semibold [&_h4]:text-[var(--apple-ink)]",
  "[&_a]:text-[var(--apple-blue)] [&_a]:underline-offset-2",
  "[&_code]:rounded-md [&_code]:bg-[var(--apple-surface-secondary)] [&_code]:px-1.5 [&_code]:py-0.5 [&_code]:font-mono [&_code]:text-[12.5px] [&_code]:text-[var(--apple-ink)]",
  "[&_pre]:my-3 [&_pre]:overflow-x-auto [&_pre]:rounded-2xl [&_pre]:border [&_pre]:border-[var(--apple-glass-border)] [&_pre]:bg-[#1c1c1e] [&_pre]:px-4 [&_pre]:py-3 [&_pre]:text-[#f5f5f7]",
  "[&_pre_code]:bg-transparent [&_pre_code]:p-0 [&_pre_code]:text-inherit",
  "[&_blockquote]:my-3 [&_blockquote]:rounded-r-2xl [&_blockquote]:border-l-[3px] [&_blockquote]:border-[var(--apple-blue)] [&_blockquote]:bg-[var(--apple-surface-secondary)] [&_blockquote]:px-4 [&_blockquote]:py-2.5 [&_blockquote]:text-[var(--apple-ink-secondary)]",
  "[&_table]:my-3 [&_table]:w-full [&_table]:border-collapse [&_table]:overflow-hidden [&_table]:rounded-xl",
  "[&_th]:border [&_th]:border-[var(--apple-glass-border)] [&_th]:bg-[var(--apple-surface-secondary)] [&_th]:px-3 [&_th]:py-2 [&_th]:text-left [&_th]:font-semibold",
  "[&_td]:border [&_td]:border-[var(--apple-glass-border)] [&_td]:px-3 [&_td]:py-2",
  "[&_hr]:my-4 [&_hr]:border-[var(--apple-glass-border)]",
].join(" ");

export function MarkdownLatexRenderer({
  content,
  className,
  emptyText,
  allowExternalImages = true,
}: MarkdownLatexRendererProps) {
  if (!content.trim()) {
    return emptyText ? (
      <p data-ui-state="empty" className="text-[13px] text-[var(--apple-ink-secondary)]">
        {emptyText}
      </p>
    ) : null;
  }

  return (
    <div className={className ? `${MARKDOWN_APPLE_CLASSES} ${className}` : MARKDOWN_APPLE_CLASSES}>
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
              return (
                <span className="md-blocked-link text-[var(--apple-ink-tertiary)] line-through">
                  {children}
                </span>
              );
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
                className="md-img rounded-xl border border-[var(--apple-glass-border)]"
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
