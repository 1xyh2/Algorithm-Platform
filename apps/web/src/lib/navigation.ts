import { isFeatureEnabled, type PlatformFeatureFlags } from "./feature-flags.ts";
import { hasRoleAtLeast, type UserRole } from "./types.ts";

export interface NavItem {
  href: string;
  label: string;
  minRole: UserRole;
  matchPrefix: string;
  featureFlag?: keyof PlatformFeatureFlags;
}

export type SubNavSection = "teach" | "org" | "admin";

export interface SubNavItem {
  href: string;
  label: string;
  minRole: UserRole;
  exact?: boolean;
  featureFlag?: keyof PlatformFeatureFlags;
}

const TOP_NAV_ITEMS: readonly NavItem[] = [
  { href: "/dashboard", label: "Home", minRole: "student", matchPrefix: "/dashboard" },
  { href: "/problems", label: "Problems", minRole: "student", matchPrefix: "/problems" },
  { href: "/workspace", label: "Coding Workspace", minRole: "student", matchPrefix: "/workspace" },
  {
    href: "/assignments",
    label: "Assignments",
    minRole: "student",
    matchPrefix: "/assignments",
    featureFlag: "assignmentsAndContests",
  },
  {
    href: "/contests",
    label: "Contests",
    minRole: "student",
    matchPrefix: "/contests",
    featureFlag: "assignmentsAndContests",
  },
  {
    href: "/templates",
    label: "Code Templates",
    minRole: "student",
    matchPrefix: "/templates",
    featureFlag: "communityAndTemplates",
  },
  {
    href: "/discussions",
    label: "Discussions",
    minRole: "student",
    matchPrefix: "/discussions",
    featureFlag: "communityAndTemplates",
  },
  { href: "/teach", label: "Teaching", minRole: "teacher", matchPrefix: "/teach" },
  { href: "/org", label: "Org Admin", minRole: "org_admin", matchPrefix: "/org" },
  { href: "/admin", label: "Platform Admin", minRole: "super_admin", matchPrefix: "/admin" },
];

const SUB_NAV_ITEMS: Record<SubNavSection, readonly SubNavItem[]> = {
  teach: [
    { href: "/teach", label: "Overview", minRole: "teacher", exact: true },
    { href: "/teach/classes", label: "Classes", minRole: "teacher" },
    { href: "/teach/problems", label: "Problems", minRole: "teacher" },
    { href: "/teach/attendance", label: "Attendance", minRole: "teacher" },
    {
      href: "/teach/board",
      label: "Teaching Board",
      minRole: "teacher",
      featureFlag: "teachingBoardLive",
    },
    {
      href: "/teach/assignments",
      label: "Assignments & Contests",
      minRole: "teacher",
      featureFlag: "assignmentsAndContests",
    },
  ],
  org: [
    { href: "/org", label: "Overview", minRole: "org_admin", exact: true },
    { href: "/org/teachers", label: "Teachers", minRole: "org_admin" },
    { href: "/org/students", label: "Students", minRole: "org_admin" },
    { href: "/org/classes", label: "Classes", minRole: "org_admin" },
    {
      href: "/org/import-tokens",
      label: "Import API Tokens",
      minRole: "org_admin",
      featureFlag: "importApiTokens",
    },
    {
      href: "/org/settings",
      label: "Settings & Audit Logs",
      minRole: "org_admin",
      featureFlag: "orgLifecycleExports",
    },
  ],
  admin: [
    { href: "/admin", label: "Overview", minRole: "super_admin", exact: true },
    { href: "/admin/orgs", label: "Organizations", minRole: "super_admin" },
    { href: "/admin/problems", label: "Public Problems", minRole: "super_admin" },
    {
      href: "/admin/import-tokens",
      label: "Import API Tokens",
      minRole: "super_admin",
      featureFlag: "importApiTokens",
    },
    {
      href: "/admin/governance",
      label: "Promotion Governance",
      minRole: "super_admin",
      featureFlag: "problemGovernance",
    },
    {
      href: "/admin/audit",
      label: "Audit Logs",
      minRole: "super_admin",
      featureFlag: "orgLifecycleExports",
    },
    {
      href: "/admin/system",
      label: "System Health",
      minRole: "super_admin",
      featureFlag: "systemAlertingOps",
    },
  ],
};

function isVisibleItem(role: UserRole, item: { minRole: UserRole; featureFlag?: keyof PlatformFeatureFlags }): boolean {
  if (!hasRoleAtLeast(role, item.minRole)) {
    return false;
  }
  if (item.featureFlag && !isFeatureEnabled(item.featureFlag)) {
    return false;
  }
  return true;
}

export function getVisibleTopNavItems(role: UserRole): NavItem[] {
  return TOP_NAV_ITEMS.filter((item) => isVisibleItem(role, item));
}

export function resolveSubNavSection(pathname: string): SubNavSection | null {
  if (pathname === "/teach" || pathname.startsWith("/teach/")) {
    return "teach";
  }
  if (pathname === "/org" || pathname.startsWith("/org/")) {
    return "org";
  }
  if (pathname === "/admin" || pathname.startsWith("/admin/")) {
    return "admin";
  }
  return null;
}

export function getVisibleSubNavItems(section: SubNavSection, role: UserRole): SubNavItem[] {
  return SUB_NAV_ITEMS[section].filter((item) => isVisibleItem(role, item));
}
