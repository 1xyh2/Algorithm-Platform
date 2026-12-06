"use client";

import { motion } from "motion/react";
import type { ReactNode } from "react";

import { APPLE_SPRING_SNAPPY, APPLE_TAP_SCALE } from "@/components/ui/motion-presets";

type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
type ButtonSize = "sm" | "md" | "lg";

interface AppleButtonProps {
  children: ReactNode;
  variant?: ButtonVariant;
  size?: ButtonSize;
  type?: "button" | "submit" | "reset";
  disabled?: boolean;
  fullWidth?: boolean;
  className?: string;
  onClick?: () => void;
  "data-testid"?: string;
  "aria-label"?: string;
}

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
  primary:
    "bg-[var(--apple-blue-solid)] text-white hover:bg-[var(--apple-blue-solid-hover)] shadow-[0_2px_10px_rgba(0,113,227,0.28)] border border-transparent",
  secondary:
    "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)] border border-[var(--apple-glass-border)]",
  ghost:
    "bg-transparent text-[var(--apple-ink-secondary)] hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)] border border-transparent",
  danger:
    "bg-[var(--apple-red-soft)] text-[var(--apple-red)] hover:opacity-90 border border-transparent",
};

const SIZE_CLASSES: Record<ButtonSize, string> = {
  sm: "h-8 px-3 text-[13px] rounded-full gap-1.5",
  md: "h-10 px-4 text-[14px] rounded-xl gap-2",
  lg: "h-12 px-5 text-[15px] rounded-2xl gap-2",
};

export function AppleButton({
  children,
  variant = "secondary",
  size = "md",
  type = "button",
  disabled = false,
  fullWidth = false,
  className = "",
  onClick,
  "data-testid": dataTestId,
  "aria-label": ariaLabel,
}: AppleButtonProps) {
  return (
    <motion.button
      type={type}
      disabled={disabled}
      onClick={onClick}
      whileTap={disabled ? undefined : APPLE_TAP_SCALE}
      transition={APPLE_SPRING_SNAPPY}
      data-testid={dataTestId}
      aria-label={ariaLabel}
      className={`inline-flex cursor-pointer items-center justify-center font-medium transition-colors select-none focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--apple-blue)] disabled:cursor-not-allowed disabled:opacity-50 ${VARIANT_CLASSES[variant]} ${SIZE_CLASSES[size]} ${fullWidth ? "w-full" : ""} ${className}`}
    >
      {children}
    </motion.button>
  );
}

type BadgeTone = "neutral" | "blue" | "green" | "orange" | "red" | "purple";

const BADGE_TONES: Record<BadgeTone, string> = {
  neutral: "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink-secondary)]",
  blue: "bg-[var(--apple-blue-soft)] text-[var(--apple-blue)]",
  green: "bg-[var(--apple-green-soft)] text-[var(--apple-green)]",
  orange: "bg-[var(--apple-orange-soft)] text-[var(--apple-orange)]",
  red: "bg-[var(--apple-red-soft)] text-[var(--apple-red)]",
  purple: "bg-[var(--apple-purple-soft)] text-[var(--apple-purple)]",
};

export function AppleBadge({
  children,
  tone = "neutral",
  className = "",
  "data-testid": dataTestId,
}: {
  children: ReactNode;
  tone?: BadgeTone;
  className?: string;
  "data-testid"?: string;
}) {
  return (
    <span
      data-testid={dataTestId}
      className={`inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[12px] font-medium apple-tabular whitespace-nowrap ${BADGE_TONES[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

export function AppleCard({
  children,
  variant = "elevated",
  className = "",
  "data-testid": dataTestId,
}: {
  children: ReactNode;
  variant?: "elevated" | "glass" | "recessed";
  className?: string;
  "data-testid"?: string;
}) {
  const surface =
    variant === "glass"
      ? "apple-glass"
      : variant === "recessed"
        ? "bg-[var(--apple-surface-secondary)] border border-[var(--apple-glass-border)]"
        : "bg-[var(--apple-surface)] border border-[var(--apple-glass-border)] shadow-[var(--apple-shadow-card)]";

  return (
    <section data-testid={dataTestId} className={`min-w-0 rounded-[22px] p-5 ${surface} ${className}`}>
      {children}
    </section>
  );
}

export interface SegmentedOption<T extends string> {
  value: T;
  label: string;
}

export function AppleSegmentedControl<T extends string>({
  options,
  value,
  onChange,
  layoutId,
  className = "",
  ariaLabel,
}: {
  options: readonly SegmentedOption<T>[];
  value: T;
  onChange: (value: T) => void;
  layoutId: string;
  className?: string;
  ariaLabel?: string;
}) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={`inline-flex items-center rounded-full bg-[var(--apple-surface-secondary)] p-1 border border-[var(--apple-glass-border)] ${className}`}
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="tab"
            aria-selected={active}
            onClick={() => onChange(opt.value)}
            className={`relative z-10 cursor-pointer rounded-full px-3 py-1 text-[13px] font-medium transition-colors whitespace-nowrap ${
              active ? "text-[var(--apple-ink)]" : "text-[var(--apple-ink-secondary)] hover:text-[var(--apple-ink)]"
            }`}
          >
            {active ? (
              <motion.span
                layoutId={layoutId}
                transition={APPLE_SPRING_SNAPPY}
                className="absolute inset-0 -z-10 rounded-full bg-[var(--apple-surface)] shadow-[var(--apple-shadow-sm)]"
              />
            ) : null}
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}
