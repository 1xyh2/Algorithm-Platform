import rehypeHighlight from "rehype-highlight";
import rehypeKatex from "rehype-katex";
import rehypeStringify from "rehype-stringify";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import remarkParse from "remark-parse";
import remarkRehype from "remark-rehype";
import { unified } from "unified";

export const KATEX_OPTIONS = {
  trust: false,
  strict: "ignore" as const,
  maxExpand: 200,
  throwOnError: false,
};

const ASCII_CONTROL_RE = /[\u0000-\u001F\u007F]/;
const PLATFORM_ASSET_URL_RE =
  /^\/api\/v1\/assets\/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isPlatformAssetImageUrl(rawUrl: string | null | undefined): boolean {
  if (!rawUrl) {
    return false;
  }
  return PLATFORM_ASSET_URL_RE.test(rawUrl.trim());
}

export function isSafeMarkdownUrl(rawUrl: string | null | undefined): boolean {
  if (!rawUrl) {
    return false;
  }
  if (ASCII_CONTROL_RE.test(rawUrl)) {
    return false;
  }
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    return false;
  }
  if (trimmed.includes("\\") || trimmed.startsWith("//")) {
    return false;
  }

  const firstDelim = trimmed.search(/[/?#]/);
  const head = firstDelim === -1 ? trimmed : trimmed.slice(0, firstDelim);
  if (!head.includes(":")) {
    return true;
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return false;
  }

  const protocol = parsed.protocol.toLowerCase();
  if (protocol === "http:" || protocol === "https:") {
    return /^https?:\/\//i.test(trimmed) && parsed.host.length > 0;
  }
  if (protocol === "mailto:") {
    return /^mailto:/i.test(trimmed) && parsed.pathname.trim().length > 0;
  }
  return false;
}

export function sanitizeMarkdownUrl(rawUrl: string | null | undefined): string {
  if (!rawUrl || !isSafeMarkdownUrl(rawUrl)) {
    return "";
  }
  return rawUrl.trim();
}

export function sanitizeMarkdownImageUrl(
  rawUrl: string | null | undefined,
  allowExternalImages = true,
): string {
  const safe = sanitizeMarkdownUrl(rawUrl);
  if (!safe) {
    return "";
  }
  if (!allowExternalImages && !isPlatformAssetImageUrl(safe)) {
    return "";
  }
  return safe;
}

export interface SanitizeUrlsOptions {
  allowExternalImages?: boolean;
}

interface HastNode {
  type?: string;
  tagName?: string;
  properties?: Record<string, unknown>;
  children?: HastNode[];
}

const DISALLOWED_TAGS = new Set([
  "script",
  "iframe",
  "object",
  "embed",
  "style",
  "form",
  "base",
  "meta",
  "link",
]);

function sanitizeHastNode(node: HastNode, allowExternalImages: boolean): HastNode | null {
  if (node.type === "raw") {
    return null;
  }

  if (node.type === "element") {
    const tag = (node.tagName || "").toLowerCase();
    if (DISALLOWED_TAGS.has(tag)) {
      return null;
    }

    if (tag === "img") {
      const rawSrc =
        node.properties && typeof node.properties.src === "string" ? node.properties.src : "";
      const safeSrc = sanitizeMarkdownImageUrl(rawSrc, allowExternalImages);
      if (!safeSrc) {
        return null;
      }
      if (!node.properties) {
        node.properties = {};
      }
      node.properties.src = safeSrc;
    }

    if (node.properties) {
      for (const key of Object.keys(node.properties)) {
        if (key.toLowerCase().startsWith("on")) {
          delete node.properties[key];
        }
      }

      if (tag === "a" && "href" in node.properties) {
        const rawHref = typeof node.properties.href === "string" ? node.properties.href : "";
        const safeHref = sanitizeMarkdownUrl(rawHref);
        if (!safeHref) {
          delete node.properties.href;
        } else {
          node.properties.href = safeHref;
        }
      }
    }
  }

  if (Array.isArray(node.children)) {
    const cleanedChildren: HastNode[] = [];
    for (const child of node.children) {
      const cleaned = sanitizeHastNode(child, allowExternalImages);
      if (cleaned !== null) {
        cleanedChildren.push(cleaned);
      }
    }
    node.children = cleanedChildren;
  }

  return node;
}

export function rehypeSanitizeUrls(options?: SanitizeUrlsOptions) {
  const allowExternalImages = options?.allowExternalImages ?? true;
  return (tree: HastNode): void => {
    sanitizeHastNode(tree, allowExternalImages);
  };
}

export function renderSafeMarkdownToHtml(
  markdown: string,
  options?: SanitizeUrlsOptions,
): string {
  const file = unified()
    .use(remarkParse)
    .use(remarkGfm)
    .use(remarkMath)
    .use(remarkRehype, { allowDangerousHtml: false })
    .use(rehypeKatex, KATEX_OPTIONS)
    .use(rehypeSanitizeUrls, options)
    .use(rehypeHighlight, { detect: false, ignoreMissing: true })
    .use(rehypeStringify, { allowDangerousHtml: false })
    .processSync(markdown);

  return String(file);
}
