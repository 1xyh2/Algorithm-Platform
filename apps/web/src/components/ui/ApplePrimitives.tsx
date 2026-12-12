"use client";

import { ChevronDown, SlidersHorizontal, Upload } from "lucide-react";
import { motion } from "motion/react";
import type { ChangeEvent, ReactNode, Ref } from "react";

import { APPLE_SPRING_SNAPPY, APPLE_TAP_SCALE } from "@/components/ui/motion-presets";
import { CONSOLE_BADGE_TONES, type ConsoleBadgeTone } from "@/lib/console-contrast";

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
  "aria-expanded"?: boolean;
  "aria-controls"?: string;
}

const VARIANT_CLASSES: Record<ButtonVariant, string> = {
  primary:
    "bg-[var(--apple-blue-solid)] text-white hover:bg-[var(--apple-blue-solid-hover)] shadow-[0_2px_10px_rgba(0,113,227,0.28)] border border-transparent",
  secondary:
    "bg-[var(--apple-surface-secondary)] text-[var(--apple-ink)] hover:bg-[var(--apple-surface-tertiary)] border border-[var(--apple-glass-border)]",
  ghost:
    "bg-transparent text-[var(--apple-ink-secondary)] hover:bg-[var(--apple-surface-secondary)] hover:text-[var(--apple-ink)] border border-transparent",
  danger:
    "bg-[#fdecec] text-[#b31412] hover:bg-[#fad7d7] dark:bg-[#3f1417] dark:text-[#fca5a5] dark:hover:bg-[#521a1e] border border-transparent",
};

const SIZE_CLASSES: Record<ButtonSize, string> = {
  sm: "h-9 px-3 text-[13px] rounded-xl gap-1.5",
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
  "aria-expanded": expanded,
  "aria-controls": controls,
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
      aria-expanded={expanded}
      aria-controls={controls}
      className={`inline-flex shrink-0 cursor-pointer items-center justify-center whitespace-nowrap font-medium transition-colors select-none focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[var(--apple-blue)] disabled:cursor-not-allowed disabled:opacity-50 ${VARIANT_CLASSES[variant]} ${SIZE_CLASSES[size]} ${fullWidth ? "w-full" : ""} ${className}`}
    >
      {children}
    </motion.button>
  );
}

export function FilterToggle({
  expanded,
  "aria-controls": controls,
  count,
  onToggle,
}: {
  expanded: boolean;
  "aria-controls": string;
  count: number;
  onToggle: () => void;
}) {
  return (
    <AppleButton aria-expanded={expanded} aria-controls={controls} onClick={onToggle}>
      <SlidersHorizontal className="h-4 w-4" aria-hidden />
      筛选{count > 0 ? `（${count}）` : ""}
      <ChevronDown
        aria-hidden
        className={`h-4 w-4 motion-safe:transition-transform ${expanded ? "rotate-180" : ""}`}
      />
    </AppleButton>
  );
}

type BadgeTone = ConsoleBadgeTone;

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
      className={`inline-flex shrink-0 items-center gap-1 rounded-full px-2.5 py-0.5 text-[12px] font-medium apple-tabular whitespace-nowrap ${CONSOLE_BADGE_TONES[tone]} ${className}`}
    >
      {children}
    </span>
  );
}

export function AppleCard({
  id,
  children,
  variant = "elevated",
  className = "",
  "data-testid": dataTestId,
}: {
  children: ReactNode;
  id?: string;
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
    <section id={id} data-testid={dataTestId} className={`min-w-0 rounded-[18px] p-4 sm:p-5 ${surface} ${className}`}>
      {children}
    </section>
  );
}

export interface SegmentedOption<T extends string> {
  testId?: string;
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
  manualActivation = false,
}: {
  options: readonly SegmentedOption<T>[];
  value: T;
  onChange: (value: T) => void;
  layoutId: string;
  className?: string;
  ariaLabel?: string;
  manualActivation?: boolean;
}) {
  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={`inline-flex max-w-full items-center overflow-x-auto rounded-full bg-[var(--apple-surface-secondary)] p-1 border border-[var(--apple-glass-border)] ${className}`}
    >
      {options.map((opt, index) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="tab"
            aria-selected={active}
            data-testid={opt.testId}
            tabIndex={active ? 0 : -1}
            onKeyDown={(event) => {
              const last = options.length - 1;
              const next =
                event.key === "ArrowRight" ? (index + 1) % options.length :
                event.key === "ArrowLeft" ? (index + last) % options.length :
                event.key === "Home" ? 0 :
                event.key === "End" ? last : null;
              if (next === null) return;
              event.preventDefault();
              const tabs = event.currentTarget.parentElement?.querySelectorAll("button");
              tabs?.[next]?.focus();
              if (!manualActivation) onChange(options[next].value);
            }}
            onClick={() => onChange(opt.value)}
            className={`relative z-10 shrink-0 cursor-pointer rounded-full px-3 py-1.5 text-[13px] font-medium transition-colors whitespace-nowrap ${
              active
                ? "text-[var(--apple-ink)]"
                : "text-[#48484a] hover:text-[var(--apple-ink)] dark:text-[#c7c7cc] dark:hover:text-[var(--apple-ink)]"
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

export interface AppleFileInputProps {
  id?: string;
  inputRef?: Ref<HTMLInputElement>;
  accept?: string;
  multiple?: boolean;
  disabled?: boolean;
  selectedLabel?: string | null;
  placeholder?: string;
  buttonLabel?: string;
  className?: string;
  "aria-label"?: string;
  "data-testid"?: string;
  onChange: (event: ChangeEvent<HTMLInputElement>) => void;
}

export function AppleFileInput({
  id,
  inputRef,
  accept,
  multiple = false,
  disabled = false,
  selectedLabel,
  placeholder = "未选择文件",
  buttonLabel = "选择文件",
  className = "",
  "aria-label": ariaLabel,
  "data-testid": dataTestId,
  onChange,
}: AppleFileInputProps) {
  return (
    <label
      className={`group flex h-10 min-w-0 w-full items-center gap-2.5 rounded-xl border border-[var(--apple-glass-border)] bg-[var(--apple-surface-secondary)] px-2 text-[13.5px] transition-colors focus-within:border-[var(--apple-blue)] focus-within:bg-[var(--apple-surface)] hover:border-[var(--apple-blue)]/40 ${
        disabled ? "cursor-not-allowed opacity-50" : "cursor-pointer"
      } ${className}`}
    >
      <input
        ref={inputRef}
        id={id}
        type="file"
        accept={accept}
        multiple={multiple}
        disabled={disabled}
        aria-label={ariaLabel}
        data-testid={dataTestId}
        onChange={onChange}
        className="sr-only"
      />
      <span className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded-lg border border-[var(--apple-glass-border)] bg-[var(--apple-surface)] px-2.5 text-[12.5px] font-medium text-[var(--apple-ink)] shadow-[var(--apple-shadow-sm)] transition-colors group-hover:border-[var(--apple-blue)]/35">
        <Upload className="h-3.5 w-3.5 text-[var(--apple-blue)]" strokeWidth={1.8} />
        <span>{buttonLabel}</span>
      </span>
      <span
        className={`min-w-0 flex-1 truncate text-[13px] ${
          selectedLabel ? "font-medium text-[var(--apple-ink)]" : "text-[var(--apple-ink-secondary)]"
        }`}
      >
        {selectedLabel || placeholder}
      </span>
    </label>
  );
}
