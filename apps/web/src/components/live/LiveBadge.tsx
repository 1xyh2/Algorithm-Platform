import type { ReactNode } from "react";

import {
  LIVE_BADGE_TONE_CLASSES,
  type LiveBadgeTone,
} from "@/components/live/live-labels";

export function LiveBadge({
  children,
  tone = "neutral",
  className = "",
  "data-testid": dataTestId,
}: {
  children: ReactNode;
  tone?: LiveBadgeTone;
  className?: string;
  "data-testid"?: string;
}) {
  return (
    <span
      data-testid={dataTestId}
      className={`apple-tabular inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[12px] font-semibold whitespace-nowrap ${LIVE_BADGE_TONE_CLASSES[tone]} ${className}`}
    >
      {children}
    </span>
  );
}
