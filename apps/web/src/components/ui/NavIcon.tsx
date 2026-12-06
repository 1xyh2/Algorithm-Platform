"use client";

import {
  Activity,
  BookOpen,
  Building2,
  ClipboardCheck,
  Code2,
  FileCode2,
  GraduationCap,
  Home,
  KeyRound,
  LayoutDashboard,
  MessageSquare,
  Presentation,
  ScrollText,
  Settings,
  ShieldCheck,
  Trophy,
  Users,
  UserCheck,
  type LucideIcon,
} from "lucide-react";

import type { NavIconKey } from "@/lib/navigation-spaces";

const ICON_MAP = {
  home: Home,
  problems: BookOpen,
  workspace: Code2,
  assignments: ClipboardCheck,
  contests: Trophy,
  templates: FileCode2,
  discussions: MessageSquare,
  overview: LayoutDashboard,
  classes: Users,
  attendance: UserCheck,
  board: Presentation,
  teachers: GraduationCap,
  students: Users,
  tokens: KeyRound,
  settings: Settings,
  orgs: Building2,
  governance: ShieldCheck,
  audit: ScrollText,
  health: Activity,
} satisfies Record<NavIconKey, LucideIcon>;

export function NavIcon({
  name,
  className = "h-4 w-4",
}: {
  name: NavIconKey;
  className?: string;
}) {
  const Icon = ICON_MAP[name] ?? Home;
  return <Icon className={className} strokeWidth={1.8} aria-hidden="true" />;
}
