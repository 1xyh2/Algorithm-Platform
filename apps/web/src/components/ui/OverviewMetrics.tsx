import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { AppleCard } from "@/components/ui/ApplePrimitives";

interface MetricProps {
  icon: LucideIcon;
  label: string;
  value: ReactNode;
  children?: ReactNode;
  "data-testid"?: string;
}

export function OverviewMetrics({ children }: { children: ReactNode }) {
  return (
    <AppleCard className="grid grid-cols-2 gap-px overflow-hidden bg-[var(--apple-glass-border)]! p-0! min-[1160px]:grid-cols-4">
      {children}
    </AppleCard>
  );
}

export function Metric({ icon: Icon, label, value, children, "data-testid": testId }: MetricProps) {
  return (
    <div
      data-testid={testId}
      className="flex min-w-0 flex-col gap-2 bg-[var(--apple-surface)] p-4 sm:px-6 sm:py-5"
    >
      <div className="flex items-center gap-2 text-[14px] font-medium text-[var(--apple-ink-secondary)]">
        <Icon className="h-5 w-5 shrink-0 text-[var(--apple-blue)]" strokeWidth={1.8} aria-hidden />
        {label}
      </div>
      <div className="apple-tabular flex flex-1 items-center text-[24px] leading-tight font-semibold [overflow-wrap:anywhere] sm:text-[28px]">
        {value}
      </div>
      {children && (
        <div className="apple-tabular flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-[var(--apple-ink-secondary)] [overflow-wrap:anywhere]">
          {children}
        </div>
      )}
    </div>
  );
}
