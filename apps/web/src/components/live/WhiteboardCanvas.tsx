"use client";

import dynamic from "next/dynamic";

export const WhiteboardCanvas = dynamic(
  async () => {
    Object.assign(window, { EXCALIDRAW_ASSET_PATH: "/excalidraw/" });
    return (await import("./ExcalidrawWhiteboard")).ExcalidrawWhiteboard;
  },
  { ssr: false },
);
