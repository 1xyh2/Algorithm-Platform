export interface ElementVersion {
  version: number;
  versionNonce: number;
}

export function newerElement(next: ElementVersion, current?: ElementVersion) {
  return (
    !current ||
    next.version > current.version ||
    (next.version === current.version && next.versionNonce > current.versionNonce)
  );
}

export function whiteboardAssetUrl(meta: unknown) {
  if (!meta || typeof meta !== "object" || !("url" in meta) || typeof meta.url !== "string")
    return null;
  return /^\/api\/v1\/assets\/[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i.test(meta.url)
    ? meta.url
    : null;
}
