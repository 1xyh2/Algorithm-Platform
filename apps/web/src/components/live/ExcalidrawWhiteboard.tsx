"use client";

import { useEffect, useRef, useState, type RefObject } from "react";
import {
  CaptureUpdateAction,
  Excalidraw,
  MainMenu,
  getCommonBounds,
  DefaultSidebar,
  loadLibraryFromBlob,
  exportToBlob,
  restoreElements,
} from "@excalidraw/excalidraw";
import "@excalidraw/excalidraw/index.css";
import type { ExcalidrawElement } from "@excalidraw/excalidraw/element/types";
import type {
  BinaryFileData,
  ExcalidrawImperativeAPI,
  LibraryItems,
  Zoom,
} from "@excalidraw/excalidraw/types";
import { readActingOrgId } from "@/lib/acting-org";
import { uploadMediaAsset } from "@/lib/api-client";
import type { LiveWhiteboardState } from "@/lib/live-session-domain";
import type { LiveSessionWsClient } from "@/lib/live-ws-client";
import { newerElement, whiteboardAssetUrl, type ElementVersion } from "@/lib/whiteboard-sync";

type Props = {
  board: LiveWhiteboardState;
  client?: LiveSessionWsClient | null;
  review?: boolean;
  prepareToLeave?: RefObject<(() => Promise<void>) | null>;
  changingPage?: boolean;
  save?: (label?: string, preview?: string) => Promise<void>;
};

function compareSceneOrder(a: ExcalidrawElement, b: ExcalidrawElement) {
  const left = a.index ?? "";
  const right = b.index ?? "";
  return left === right ? 0 : left < right ? -1 : 1;
}

async function readImage(id: string, url: string, signal: AbortSignal): Promise<BinaryFileData> {
  const org = readActingOrgId();
  const response = await fetch(url, {
    signal,
    headers: org ? { "X-Acting-Org-Id": String(org) } : {},
  });
  if (!response.ok) throw new Error("Could not load whiteboard image.");
  const blob = await response.blob();
  const dataURL = await new Promise<BinaryFileData["dataURL"]>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result as BinaryFileData["dataURL"]);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
  return {
    id: id as BinaryFileData["id"],
    dataURL,
    mimeType: blob.type as BinaryFileData["mimeType"],
    created: Date.now(),
  };
}

export function ExcalidrawWhiteboard({ board, client, review, save, prepareToLeave, changingPage }: Props) {
  const editor = useRef<ExcalidrawImperativeAPI | null>(null);
  const [api, setApi] = useState<ExcalidrawImperativeAPI | null>(null);
  const [error, setError] = useState("");
  const [following, setFollowing] = useState(true);
  const [stencils, setStencils] = useState<LibraryItems>([]);
  const [showSave, setShowSave] = useState(false);
  const [label, setLabel] = useState("");
  const [preview, setPreview] = useState(false);
  const [saving, setSaving] = useState(false);
  const [showLaser, setShowLaser] = useState(false);
  const [localView, setLocalView] = useState({ scrollX: 0, scrollY: 0, zoom: 1 });
  const confirmed = useRef(new Map<string, ElementVersion>());
  const pendingUploads = useRef(0);
  const uploadFailures = useRef(0);
  const known = useRef(new Map<string, ElementVersion>());
  const uploaded = useRef(new Map<string, { url: string; mimeType: string }>());
  const dirty = useRef(false);
  const viewport = useRef<typeof localView | null>(null);
  const initialViewport = useRef(board.viewport);
  const followFrame = useRef(0);
  const lastPointer = useRef(0);
  const manualInput = useRef(false);
  const page = board.active_page_id;
  const pointer = board.pointer;

  useEffect(() => {
    if (!api || !client) return;
    const controller = new AbortController();
    fetch("/excalidraw/algorithm-stencils.excalidrawlib", { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) throw new Error("Could not load algorithm stencils.");
        return loadLibraryFromBlob(await response.blob(), "published");
      })
      .then((items) => {
        if (!controller.signal.aborted) setStencils(items);
      })
      .catch(() => {
        if (!controller.signal.aborted) setError("Could not load algorithm stencils.");
      });
    return () => controller.abort();
  }, [api, client]);

  useEffect(() => {
    if (!api) return;
    if (review && board.elements.length && !api.getSceneElements().length) {
      requestAnimationFrame(() => api.scrollToContent(undefined, { fitToContent: true }));
    }
    const local = new Map(api.getSceneElementsIncludingDeleted().map((el) => [el.id, el]));
    let changed = false;
    const incoming = board.elements as unknown as ExcalidrawElement[];
    const ordered = [...incoming].sort(compareSceneOrder);
    for (const remote of restoreElements(ordered, null)) {
      const version = { version: remote.version, versionNonce: remote.versionNonce };
      confirmed.current.set(remote.id, version);
      if (newerElement(remote, known.current.get(remote.id))) known.current.set(remote.id, version);
      if (newerElement(remote, local.get(remote.id))) {
        local.set(remote.id, remote);
        changed = true;
      }
    }
    if (changed) {
      const elements = Array.from(local.values()).sort(compareSceneOrder);
      api.updateScene({ elements, captureUpdate: CaptureUpdateAction.NEVER });
    }
  }, [api, board.elements, review]);

  useEffect(() => {
    if (!api) return;
    const controller = new AbortController();
    for (const [id, meta] of Object.entries(board.files)) {
      const url = whiteboardAssetUrl(meta);
      if (url && !api.getFiles()[id]) {
        readImage(id, url, controller.signal)
          .then((file) => {
            if (!controller.signal.aborted) api.addFiles([file]);
          })
          .catch(() => {
            if (!controller.signal.aborted) setError("Could not load whiteboard image.");
          });
      }
    }
    return () => controller.abort();
  }, [api, board.files]);

  useEffect(() => {
    if (!api || !client) return;
    const flush = () => {
      if (!dirty.current) return;
      const elements: ExcalidrawElement[] = [];
      const files: Record<string, unknown> = {};
      let bytes = 0;
      dirty.current = false;
      for (const el of api.getSceneElementsIncludingDeleted()) {
        if (!newerElement(el, known.current.get(el.id))) continue;
        // Excalidraw mutates this placeholder when generateIdForFile resolves.
        if (el.type === "image" && !el.fileId && !el.isDeleted) continue;
        const json = JSON.stringify(el);
        const size = new TextEncoder().encode(json).length + 256;
        if (size > 62 * 1024 || /data:image\//i.test(json)) {
          setError(
            "This element exceeds the whiteboard message limit or contains inline image data.",
          );
          continue;
        }
        if (bytes + size > 62 * 1024) {
          dirty.current = true;
          break;
        }
        if (el.type === "image" && el.fileId && uploaded.current.has(el.fileId)) {
          files[el.fileId] = uploaded.current.get(el.fileId);
        }
        bytes += size;
        elements.push(el);
      }
      if (elements.length && client.sendWbElementsDelta({ page_id: page, elements, files })) {
        for (const el of elements)
          known.current.set(el.id, { version: el.version, versionNonce: el.versionNonce });
      } else if (elements.length) dirty.current = true;
    };
    let mounted = true;
    if (prepareToLeave) {
      prepareToLeave.current = async () => {
        const failures = uploadFailures.current;
        // A successful socket write can still be rejected by the server.
        known.current = new Map(confirmed.current);
        let lastProgress = Date.now();
        let remaining = Infinity;
        let uploading = pendingUploads.current;
        while (mounted) {
          if (uploadFailures.current !== failures)
            throw new Error("Image upload failed. Paste the image again before changing pages.");
          if (!client.isOpen())
            throw new Error("Could not sync this page. Check your connection and try again.");

          const pending = api.getSceneElementsIncludingDeleted().filter(
            (el) => newerElement(el, confirmed.current.get(el.id)),
          );
          if (!pending.length && !pendingUploads.current) return;
          if (pending.length < remaining || uploading !== pendingUploads.current)
            lastProgress = Date.now();
          uploading = pendingUploads.current;
          if (uploading && Date.now() - lastProgress >= 60_000)
            throw new Error("Image upload is still pending. Try changing pages when it finishes.");
          if (!uploading && Date.now() - lastProgress >= 5000)
            throw new Error("Your edits have not been confirmed. Try changing pages again.");
          remaining = pending.length;
          dirty.current = true;
          flush();
          await new Promise((resolve) => setTimeout(resolve, 55));
        }
        throw new Error("The whiteboard page changed.");
      };
    }
    const initial = initialViewport.current;
    if (initial.page_id === page) {
      api.updateScene({
        appState: {
          scrollX: initial.scrollX,
          scrollY: initial.scrollY,
          zoom: { value: initial.zoom as Zoom["value"] },
        },
      });
    } else {
      viewport.current = { scrollX: 0, scrollY: 0, zoom: 1 };
    }
    const updates = window.setInterval(flush, 55);
    const pans = window.setInterval(() => {
      if (viewport.current && client.sendWbViewport({ page_id: page, ...viewport.current }))
        viewport.current = null;
    }, 120);
    return () => {
      mounted = false;
      if (prepareToLeave) prepareToLeave.current = null;
      flush();
      clearInterval(updates);
      clearInterval(pans);
    };
  }, [api, client, page, prepareToLeave]);

  useEffect(() => {
    if (!api || client || review || !following || board.viewport.page_id !== page) return;
    const { scrollX, scrollY, zoom } = board.viewport;
    manualInput.current = false;
    const start = api.getAppState();
    const startTime = performance.now();
    const move = (now: number) => {
      const t = Math.min(1, (now - startTime) / 100);
      api.updateScene({
        appState: {
          scrollX: start.scrollX + (scrollX - start.scrollX) * t,
          scrollY: start.scrollY + (scrollY - start.scrollY) * t,
          zoom: { value: (start.zoom.value + (zoom - start.zoom.value) * t) as Zoom["value"] },
        },
      });
      if (t < 1) followFrame.current = requestAnimationFrame(move);
    };
    followFrame.current = requestAnimationFrame(move);
    return () => cancelAnimationFrame(followFrame.current);
  }, [api, client, review, following, page, board.viewport]);

  useEffect(() => {
    setShowLaser(Boolean(pointer?.visible));
    const timer = setTimeout(() => setShowLaser(false), 800);
    return () => clearTimeout(timer);
  }, [pointer]);

  function startManualNavigation() {
    manualInput.current = true;
    cancelAnimationFrame(followFrame.current);
  }

  async function saveSnapshot() {
    if (!api || !save) return;
    const confirmed = new Map(
      board.elements.map((el) => [
        el.id,
        { version: Number(el.version), versionNonce: Number(el.versionNonce ?? 0) },
      ]),
    );
    if (
      api.getSceneElementsIncludingDeleted().some((el) => newerElement(el, confirmed.get(el.id)))
    ) {
      setError("Wait for your edits to sync before saving the snapshot.");
      return;
    }
    setError("");
    setSaving(true);
    try {
      let asset: string | undefined;
      if (preview) {
        const blob = await exportToBlob({
          elements: api.getSceneElements(),
          files: api.getFiles(),
          appState: api.getAppState(),
          maxWidthOrHeight: 640,
        });
        asset = (await uploadMediaAsset(new File([blob], "preview.png", { type: "image/png" })))
          .public_id;
      }
      await save(label.trim() || undefined, asset);
      setShowSave(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not save snapshot.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="wb-canvas" inert={changingPage}>
      {error && <div role="alert">{error}</div>}
      {save && (
        <div className="wb-actions">
          <select
            aria-label="Insert algorithm stencil"
            value=""
            onChange={(e) => {
              const item = stencils.find((stencil) => stencil.id === e.target.value);
              if (!item || !api) return;
              const { width, height, zoom, scrollX, scrollY } = api.getAppState();
              const [left, top, right, bottom] = getCommonBounds(item.elements);
              const dx = width / (2 * zoom.value) - scrollX - (left + right) / 2;
              const dy = height / (2 * zoom.value) - scrollY - (top + bottom) / 2;
              const groupId = crypto.getRandomValues(new Uint32Array(4)).join("-");
              const copies = item.elements.map((el) => ({
                ...el,
                id: `${groupId}-${el.id}`,
                index: null,
                x: el.x + dx,
                y: el.y + dy,
                groupIds: [groupId],
              }));
              api.updateScene({
                elements: [...api.getSceneElementsIncludingDeleted(), ...copies],
                appState: {
                  selectedElementIds: Object.fromEntries(copies.map((el) => [el.id, true])),
                },
                captureUpdate: CaptureUpdateAction.IMMEDIATELY,
              });
              api.setActiveTool({ type: "selection" });
            }}
          >
            <option value="">Insert algorithm stencil</option>
            {stencils.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
          {showSave ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                void saveSnapshot();
              }}
            >
              <input
                aria-label="Snapshot label"
                placeholder="Snapshot label"
                maxLength={160}
                value={label}
                onChange={(e) => setLabel(e.target.value)}
              />
              <label>
                <input
                  type="checkbox"
                  checked={preview}
                  onChange={(e) => setPreview(e.target.checked)}
                />{" "}
                PNG preview
              </label>
              <button disabled={saving}>Save</button>
              <button type="button" onClick={() => setShowSave(false)}>
                Cancel
              </button>
            </form>
          ) : (
            <button data-testid="wb-save-snapshot-btn" onClick={() => setShowSave(true)}>
              Save Snapshot
            </button>
          )}
        </div>
      )}
      {!client && !review && !following && (
        <button onClick={() => setFollowing(true)}>Return to Teacher View</button>
      )}
      <div
        className="wb-surface"
        onPasteCapture={(event) => {
          if (event.clipboardData.files.length) return;
          const html = event.clipboardData.getData("text/html");
          if (!html || !/<img\b/i.test(html)) return;
          const template = document.createElement("template");
          template.innerHTML = html;
          const hasRemoteImage = Array.from(template.content.querySelectorAll("img")).some(
            (img) => {
              const source = img.getAttribute("src") ?? "";
              return (
                !/^data:image\/(png|jpeg|gif|webp);base64,/i.test(source) &&
                !whiteboardAssetUrl({ url: source })
              );
            },
          );
          if (hasRemoteImage) {
            event.preventDefault();
            event.stopPropagation();
            setError("Upload the image file to add it to the whiteboard.");
          }
        }}
        onWheelCapture={startManualNavigation}
        onPointerDownCapture={startManualNavigation}
        onKeyDownCapture={startManualNavigation}
      >
        <Excalidraw
          excalidrawAPI={(instance) => {
            editor.current = instance;
          }}
          viewModeEnabled={!client}
          validateEmbeddable={false}
          onPaste={async ({ files }) => {
            if (!client) return false;
            pendingUploads.current++;
            try {
              for (const [id, file] of Object.entries(files ?? {})) {
                if (uploaded.current.has(id) || whiteboardAssetUrl(board.files[id])) continue;
                if (!/^data:image\/(png|jpeg|gif|webp);base64,/i.test(file.dataURL)) {
                  throw new Error("Paste a PNG, JPEG, GIF or WebP image.");
                }
                const blob = await (await fetch(file.dataURL)).blob();
                const asset = await uploadMediaAsset(
                  new File([blob], "diagram", { type: blob.type }),
                );
                uploaded.current.set(id, { url: asset.url, mimeType: asset.mime_type });
              }
              return true;
            } catch (err) {
              uploadFailures.current++;
              setError(err instanceof Error ? err.message : "Could not upload pasted image.");
              return false;
            } finally {
              pendingUploads.current--;
            }
          }}
          generateIdForFile={async (file) => {
            pendingUploads.current++;
            try {
              const asset = await uploadMediaAsset(file);
              uploaded.current.set(asset.public_id, { url: asset.url, mimeType: asset.mime_type });
              return asset.public_id;
            } catch (err) {
              uploadFailures.current++;
              setError(err instanceof Error ? err.message : "Could not upload pasted image.");
              throw err;
            } finally {
              pendingUploads.current--;
            }
          }}
          onChange={() => {
            // The API exists before async initialization. Changes start after it finishes.
            if (!api) setApi(editor.current);
            dirty.current = true;
          }}
          onScrollChange={(scrollX, scrollY, zoom) => {
            const view = { scrollX, scrollY, zoom: zoom.value };
            setLocalView(view);
            if (client) viewport.current = view;
            else if (manualInput.current && !review) setFollowing(false);
          }}
          onPointerUpdate={({ pointer, button }) => {
            if (
              client &&
              pointer.tool === "laser" &&
              performance.now() - lastPointer.current > 36
            ) {
              client.sendWbPointer({
                page_id: page,
                x: pointer.x,
                y: pointer.y,
                button,
                visible: button === "down",
              });
              lastPointer.current = performance.now();
            }
          }}
        >
          <DefaultSidebar.Trigger style={{ display: "none" }} />
          <MainMenu>
            {client && (
              <MainMenu.Item onSelect={() => api?.setActiveTool({ type: "laser" })}>
                Laser pointer
              </MainMenu.Item>
            )}
          </MainMenu>
        </Excalidraw>
        {showLaser && pointer && pointer.page_id === page && (
          <span
            className="wb-laser"
            style={{
              left: (pointer.x + localView.scrollX) * localView.zoom,
              top: (pointer.y + localView.scrollY) * localView.zoom,
            }}
          />
        )}
      </div>
    </div>
  );
}
