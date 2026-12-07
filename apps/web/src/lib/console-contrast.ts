export type ConsoleBadgeTone = "neutral" | "blue" | "green" | "orange" | "red" | "purple";

export const CONSOLE_BADGE_BASE =
  "inline-flex items-center gap-1 rounded-full px-2.5 py-0.5 text-[12px] font-medium apple-tabular whitespace-nowrap";

export const CONSOLE_BADGE_TONES: Readonly<Record<ConsoleBadgeTone, string>> = {
  green: "bg-[#e6f6ec] text-[#146c2e] dark:bg-[#10351d] dark:text-[#6ee7b7]",
  blue: "bg-[#e8f2ff] text-[#0055b3] dark:bg-[#0d2847] dark:text-[#93c5fd]",
  orange: "bg-[#fff3e0] text-[#9a3412] dark:bg-[#3d230a] dark:text-[#fdba74]",
  red: "bg-[#fdecec] text-[#b31412] dark:bg-[#3f1417] dark:text-[#fca5a5]",
  purple: "bg-[#f3e8ff] text-[#6b21a8] dark:bg-[#2e1045] dark:text-[#d8b4fe]",
  neutral: "bg-[#f2f2f7] text-[#3a3a3c] dark:bg-[#2c2c2e] dark:text-[#e5e5ea]",
};

export const CONSOLE_BANNER_TONES: Readonly<Record<"green" | "blue" | "orange" | "red", string>> = {
  green:
    "border border-[#b7e4c7] bg-[#e6f6ec] text-[#146c2e] dark:border-[#1e5c35] dark:bg-[#10351d] dark:text-[#6ee7b7]",
  blue: "border border-[#b6d4fe] bg-[#e8f2ff] text-[#0055b3] dark:border-[#1e4b7a] dark:bg-[#0d2847] dark:text-[#93c5fd]",
  orange:
    "border border-[#fed7aa] bg-[#fff3e0] text-[#9a3412] dark:border-[#7c2d12] dark:bg-[#3d230a] dark:text-[#fdba74]",
  red: "border border-[#f5c2c7] bg-[#fdecec] text-[#b31412] dark:border-[#6e2228] dark:bg-[#3f1417] dark:text-[#fca5a5]",
};

export const CONSOLE_ICON_TONES: Readonly<
  Record<"green" | "blue" | "orange" | "red" | "purple", string>
> = {
  green: "bg-[#e6f6ec] text-[#146c2e] dark:bg-[#10351d] dark:text-[#6ee7b7]",
  blue: "bg-[#e8f2ff] text-[#0055b3] dark:bg-[#0d2847] dark:text-[#93c5fd]",
  orange: "bg-[#fff3e0] text-[#9a3412] dark:bg-[#3d230a] dark:text-[#fdba74]",
  red: "bg-[#fdecec] text-[#b31412] dark:bg-[#3f1417] dark:text-[#fca5a5]",
  purple: "bg-[#f3e8ff] text-[#6b21a8] dark:bg-[#2e1045] dark:text-[#d8b4fe]",
};

export const CONSOLE_DANGER_BTN_CLASS =
  "bg-[#fdecec]! text-[#b31412]! hover:bg-[#fad7d7]! dark:bg-[#3f1417]! dark:text-[#fca5a5]! dark:hover:bg-[#521b20]!";

export const CONSOLE_LINK_CLASS =
  "font-medium text-[#0055b3] hover:underline dark:text-[#93c5fd]";

export const CONSOLE_ERROR_TEXT_CLASS = "text-[#b31412] dark:text-[#fca5a5]";

export const CONSOLE_SELECTED_CARD_CLASS =
  "border-[#0055b3] bg-[var(--apple-surface)] ring-2 ring-[#0055b3]/25 dark:border-[#60a5fa] dark:bg-[var(--apple-surface)] dark:ring-[#60a5fa]/35";

export const CONSOLE_SELECTED_ROW_CLASS =
  "bg-[#f0f7ff] shadow-[inset_3px_0_0_#0055b3] dark:bg-[#132338] dark:shadow-[inset_3px_0_0_#60a5fa]";

export const CONSOLE_PURPLE_PILL_CLASS =
  "border border-[#d8b4fe]/70 bg-[#f3e8ff] text-[#6b21a8] hover:bg-[#e9d5ff] dark:border-[#6b21a8]/70 dark:bg-[#2e1045] dark:text-[#d8b4fe] dark:hover:bg-[#3d175c]";

export const CONSOLE_BLUE_PILL_CLASS =
  "border border-[#b6d4fe]/80 bg-[#e8f2ff] text-[#0055b3] hover:bg-[#d8e8ff] dark:border-[#1e4b7a] dark:bg-[#0d2847] dark:text-[#93c5fd] dark:hover:bg-[#13365e]";

export const CONSOLE_KPI_TEXT_TONES: Readonly<
  Record<"blue" | "green" | "orange" | "red", string>
> = {
  blue: "text-[#0055b3] dark:text-[#60a5fa]",
  green: "text-[#146c2e] dark:text-[#6ee7b7]",
  orange: "text-[#9a3412] dark:text-[#fdba74]",
  red: "text-[#b31412] dark:text-[#fca5a5]",
};

export function consoleBadgeClass(tone: ConsoleBadgeTone, extraClass = ""): string {
  return extraClass
    ? `${CONSOLE_BADGE_BASE} ${CONSOLE_BADGE_TONES[tone]} ${extraClass}`
    : `${CONSOLE_BADGE_BASE} ${CONSOLE_BADGE_TONES[tone]}`;
}
