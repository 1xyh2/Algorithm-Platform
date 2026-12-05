"use client";

import { useEffect, useRef, useState } from "react";

import { MarkdownLatexRenderer } from "@/components/MarkdownLatexRenderer";
import { ApiClientError, isAbortError, uploadMediaAsset } from "@/lib/api-client";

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
      const cleanAlt = file.name.replace(/\.[^.]+$/, "").replace(/[[\]()]/g, "").trim() || "image";
      insertAtCursor(`\n\n![${cleanAlt}](${uploaded.url})\n\n`);
    } catch (err: unknown) {
      if (controller.signal.aborted || epoch !== scopeEpochRef.current || isAbortError(err)) {
        return;
      }
      const msg =
        err instanceof ApiClientError || err instanceof Error
          ? err.message
          : "Image upload failed";
      setUploadError(msg);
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
    <div className="md-editor-wrap">
      <div className="md-editor-header">
        <label htmlFor={id} className="md-editor-label">
          {label}
        </label>
        <div className="md-editor-toolbar">
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={() => insertAtCursor("**bold**")}
            title="Bold"
          >
            Bold
          </button>
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={() => insertAtCursor("$a^2 + b^2 = c^2$")}
            title="Inline LaTeX"
          >
            $Math$
          </button>
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={() => insertAtCursor("\n$$\n\\sum_{i=1}^{n} a_i\n$$\n")}
            title="Display LaTeX"
          >
            $$Block$$
          </button>
          <button
            type="button"
            className="btn btn-sm btn-ghost"
            onClick={() => insertAtCursor("\n```cpp\n// code\n```\n")}
            title="Code Block"
          >
            Code
          </button>
          {allowImageUpload ? (
            <>
              <input
                ref={fileInputRef}
                type="file"
                accept="image/png,image/jpeg,image/webp,image/gif"
                style={{ display: "none" }}
                data-testid={testIdPrefix ? `${testIdPrefix}-image-input` : undefined}
                onChange={(e) => void handleFileChange(e)}
              />
              <button
                type="button"
                className="btn btn-sm"
                disabled={uploading}
                data-testid={testIdPrefix ? `${testIdPrefix}-image-btn` : undefined}
                onClick={() => fileInputRef.current?.click()}
              >
                {uploading ? "Uploading..." : "Upload Image"}
              </button>
            </>
          ) : null}
          <div className="md-mode-group" role="group" aria-label={`${label} preview mode`}>
            {(["split", "write", "preview"] as const).map((opt) => (
              <button
                key={opt}
                type="button"
                className={`btn btn-sm ${mode === opt ? "btn-primary" : "btn-ghost"}`}
                onClick={() => setMode(opt)}
              >
                {opt === "split" ? "Split" : opt === "write" ? "Write" : "Preview"}
              </button>
            ))}
          </div>
        </div>
      </div>

      {uploadError ? (
        <div className="alert alert-danger" role="alert">
          {uploadError}
        </div>
      ) : null}

      <div className={`md-editor-body md-editor-${mode}`}>
        {mode !== "preview" ? (
          <textarea
            ref={textareaRef}
            id={id}
            className="md-textarea mono"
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
          />
        ) : null}
        {mode !== "write" ? (
          <div
            className="md-preview-pane"
            data-testid={testIdPrefix ? `${testIdPrefix}-preview` : undefined}
          >
            <MarkdownLatexRenderer
              content={value}
              allowExternalImages={allowExternalImages}
              emptyText="Live Markdown + LaTeX preview..."
            />
          </div>
        ) : null}
      </div>
    </div>
  );
}
