"use client";

import { Bold, Code2, Columns2, Eye, ImagePlus, PencilLine, Sigma, SquareFunction } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { getLocalizedApiError, isAbortError, uploadMediaAsset } from "@/lib/api-client";

interface MarkdownLatexEditorProps {
  id: string;
  label: string;
  value: string;
  onChange: (next: string) => void;
  placeholder?: string;
  rows?: number;
  allowImageUpload?: boolean;
  allowExternalImages?: boolean;
  actingOrgId?: number | null;
  testIdPrefix?: string;
}

type EditorMode = "split" | "write" | "preview";

const MODE_LABELS: Record<EditorMode, string> = {
  split: "分栏",
  write: "编辑",
  preview: "预览",
};

export function MarkdownLatexEditor({
  id,
  label,
  value,
  onChange,
  placeholder,
  rows = 8,
  allowImageUpload = true,
  allowExternalImages = true,
  actingOrgId,
  testIdPrefix,
}: MarkdownLatexEditorProps) {
  const [mode, setMode] = useState<EditorMode>("split");
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const uploadControllerRef = useRef<AbortController | null>(null);
  const scopeEpochRef = useRef(0);

  useEffect(() => {
    scopeEpochRef.current += 1;
    uploadControllerRef.current?.abort();
    uploadControllerRef.current = null;
    setUploading(false);
    setUploadError(null);
    return () => {
      scopeEpochRef.current += 1;
      uploadControllerRef.current?.abort();
      uploadControllerRef.current = null;
    };
  }, [actingOrgId]);

  const insertAtCursor = (snippet: string) => {
    const el = textareaRef.current;
    if (!el) {
      onChange(value ? `${value}\n${snippet}` : snippet);
      return;
    }
    const start = el.selectionStart ?? value.length;
    const end = el.selectionEnd ?? value.length;
    const next = `${value.slice(0, start)}${snippet}${value.slice(end)}`;
    onChange(next);
    requestAnimationFrame(() => {
      el.focus();
      const pos = start + snippet.length;
      el.setSelectionRange(pos, pos);
    });
  };

  const uploadImageFile = async (file: File) => {
    uploadControllerRef.current?.abort();
    const controller = new AbortController();
    uploadControllerRef.current = controller;
    const epoch = scopeEpochRef.current;

    setUploading(true);
    setUploadError(null);
    try {
      const uploaded = await uploadMediaAsset(file, actingOrgId, controller.signal);
      if (controller.signal.aborted || epoch !== scopeEpochRef.current) {
        return;
      }
      const cleanAlt = file.name.replace(/\.[^.]+$/, "").replace(/[[\]()]/g, "").trim() || "图片";
      insertAtCursor(`\n\n![${cleanAlt}](${uploaded.url})\n\n`);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      setUploadError(getLocalizedApiError(err, "图片上传失败，请稍后重试"));
    } finally {
      if (epoch === scopeEpochRef.current) {
        setUploading(false);
      }
    }
  };

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) {
      return;
    }
    await uploadImageFile(file);
  };

  const handlePaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    if (!allowImageUpload) {
      return;
    }
    const items = event.clipboardData?.items;
    if (!items) {
      return;
    }
    for (let i = 0; i < items.length; i += 1) {
      const item = items[i];
      if (item.kind === "file" && item.type.startsWith("image/")) {
        const file = item.getAsFile();
        if (file) {
          event.preventDefault();
          void uploadImageFile(file);
          return;
        }
      }
    }
  };

  const handleDrop = (event: React.DragEvent<HTMLTextAreaElement>) => {
    if (!allowImageUpload) {
      return;
    }
    const file = event.dataTransfer?.files?.[0];
    if (file && file.type.startsWith("image/")) {
      event.preventDefault();
      void uploadImageFile(file);
    }
  };

  return (
    <div className="space-y-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <label htmlFor={id} className="text-[13px] font-semibold text-[var(--apple-ink)]">
          {label}
        </label>

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() => insertAtCursor("**加粗**")}
            title="加粗"
            className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-full px-2.5 text-[12px] font-medium text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)]"
          >
            <Bold className="h-3.5 w-3.5" strokeWidth={1.9} />
            <span>加粗</span>
          </button>
          <button
            type="button"
            onClick={() => insertAtCursor("$a^2 + b^2 = c^2$")}
            title="行内公式"
            className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-full px-2.5 text-[12px] font-medium text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)]"
          >
            <Sigma className="h-3.5 w-3.5" strokeWidth={1.9} />
            <span>行内公式</span>
          </button>
          <button
            type="button"
            onClick={() => insertAtCursor("\n$$\n\\sum_{i=1}^{n} a_i\n$$\n")}
            title="块级公式"
            className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-full px-2.5 text-[12px] font-medium text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)]"
          >
            <SquareFunction className="h-3.5 w-3.5" strokeWidth={1.9} />
            <span>块级公式</span>
          </button>
          <button
            type="button"
            onClick={() => insertAtCursor("\n```cpp\n// 代码\n```\n")}
            title="代码块"
            className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-full px-2.5 text-[12px] font-medium text-[var(--apple-ink-secondary)] transition-colors hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)]"
          >
            <Code2 className="h-3.5 w-3.5" strokeWidth={1.9} />
            <span>代码块</span>
          </button>

          {allowImageUpload ? (
            <>
              <input
                ref={fileInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp,image/gif"
                className="hidden"
                data-testid={testIdPrefix ? `${testIdPrefix}-image-input` : undefined}
                onChange={(e) => void handleFileChange(e)}
              />
              <button
                type="button"
                disabled={uploading}
                data-testid={testIdPrefix ? `${testIdPrefix}-image-btn` : undefined}
                onClick={() => fileInputRef.current?.click()}
                className="inline-flex h-7 cursor-pointer items-center gap-1 rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2.5 text-[12px] font-medium text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)] disabled:cursor-not-allowed disabled:opacity-50"
              >
                <ImagePlus className="h-3.5 w-3.5" strokeWidth={1.8} />
                <span>{uploading ? "上传中..." : "上传图片"}</span>
              </button>
            </>
          ) : null}

          <div
            role="group"
            aria-label={`${label}视图模式`}
            className="inline-flex items-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] p-0.5"
          >
            {(["split", "write", "preview"] as const).map((opt) => {
              const active = mode === opt;
              return (
                <button
                  key={opt}
                  type="button"
                  onClick={() => setMode(opt)}
                  className={`inline-flex h-6 cursor-pointer items-center gap-1 rounded-full px-2.5 text-[12px] font-medium transition-colors ${
                    active
                      ? "bg-[var(--apple-surface)] text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)]"
                      : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
                  }`}
                >
                  {opt === "split" ? (
                    <Columns2 className="h-3 w-3" strokeWidth={1.8} />
                  ) : opt === "write" ? (
                    <PencilLine className="h-3 w-3" strokeWidth={1.8} />
                  ) : (
                    <Eye className="h-3 w-3" strokeWidth={1.8} />
                  )}
                  <span>{MODE_LABELS[opt]}</span>
                </button>
              );
            })}
          </div>
        </div>
      </div>

      {uploadError ? (
        <div
          role="alert"
          className="rounded-2xl bg-[var(--apple-red-soft)] px-3.5 py-2.5 text-[13px] font-medium text-[var(--apple-red)]"
        >
          {uploadError}
        </div>
      ) : null}

      <div className={`grid gap-3 ${mode === "split" ? "grid-cols-1 lg:grid-cols-2" : "grid-cols-1"}`}>
        {mode !== "preview" ? (
          <textarea
            ref={textareaRef}
            id={id}
            rows={rows}
            value={value}
            placeholder={placeholder}
            data-testid={testIdPrefix ? `${testIdPrefix}-textarea` : undefined}
            onChange={(e) => onChange(e.target.value)}
            onPaste={handlePaste}
            onDragOver={(e) => {
              if (allowImageUpload && e.dataTransfer?.types?.includes("Files")) {
                e.preventDefault();
              }
            }}
            onDrop={handleDrop}
            className="w-full resize-y rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-3.5 py-2.5 font-mono text-[13px] leading-relaxed text-[var(--apple-ink)] outline-none transition-colors placeholder:text-[var(--apple-ink-tertiary)] focus:border-[var(--apple-blue)] focus:ring-2 focus:ring-[var(--apple-blue-soft)]"
          />
        ) : null}

        {mode !== "write" ? (
          <div
            data-testid={testIdPrefix ? `${testIdPrefix}-preview` : undefined}
            className="min-h-[140px] overflow-auto rounded-2xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)]/70 px-4 py-3"
          >
            <MarkdownLatexRenderer
              content={value}
              allowExternalImages={allowExternalImages}
              emptyText="实时预览内容将在此处显示"
            />
          </div>
        ) : null}
      </div>
    </div>
  );
}
