"use client";

import { motion } from "motion/react";
import { Moon, Sun } from "lucide-react";

import { APPLE_SPRING_SNAPPY, APPLE_TAP_SCALE } from "@/components/ui/motion-presets";
import { useTheme } from "@/components/ui/ThemeProvider";

export function BrandMark({
  size = "md",
  inverted = false,
  symbolOnly = false,
}: {
  size?: "sm" | "md" | "lg";
  inverted?: boolean;
  symbolOnly?: boolean;
}) {
  const boxSize =
    size === "lg" ? "h-11 w-11 rounded-[14px] text-[15px]" : size === "sm" ? "h-7 w-7 rounded-[9px] text-[11px]" : "h-9 w-9 rounded-[10px] text-[13px]";
  const textSize =
    size === "lg" ? "text-[22px]" : size === "sm" ? "text-[14px]" : "text-[17px]";

  return (
    <span className="inline-flex items-center gap-2.5 select-none">
      <span
        className={`${boxSize} inline-flex items-center justify-center font-mono font-bold tracking-tight text-white shadow-sm`}
        style={{
          background:
            "linear-gradient(145deg, var(--apple-blue) 0%, color-mix(in srgb, var(--apple-blue) 78%, #000000) 100%)",
          boxShadow: "inset 0 1px 0 rgba(255,255,255,0.35), 0 2px 8px rgba(0,113,227,0.28)",
        }}
      >
        OI
      </span>
      {!symbolOnly && <span
        className={`${textSize} apple-heading font-semibold tracking-tight ${
          inverted ? "text-white" : "text-[var(--apple-ink)]"
        }`}
      >
        Luogu Father
      </span>}
    </span>
  );
}

export function ThemeToggle({ className = "" }: { className?: string }) {
  const { resolvedTheme, toggleTheme } = useTheme();
  const isDark = resolvedTheme === "dark";

  return (
    <motion.button
      type="button"
      whileTap={APPLE_TAP_SCALE}
      transition={APPLE_SPRING_SNAPPY}
      onClick={toggleTheme}
      aria-label={isDark ? "切换浅色外观" : "切换深色外观"}
      title={isDark ? "浅色外观" : "深色外观"}
      className={`inline-flex h-9 w-9 cursor-pointer items-center justify-center rounded-full border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] text-[var(--apple-ink)] transition-colors hover:bg-[var(--apple-surface-tertiary)] ${className}`}
    >
      {isDark ? <Sun className="h-4 w-4" strokeWidth={1.8} /> : <Moon className="h-4 w-4" strokeWidth={1.8} />}
    </motion.button>
  );
}
