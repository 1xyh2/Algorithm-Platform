import { isFeatureEnabled, type PlatformFeatureFlags } from "./feature-flags.ts";
import type { UserRole } from "./types.ts";

export type RoleSpaceId = "study" | "teach" | "org" | "admin";

export type NavIconKey =
  | "home"
  | "problems"
  | "workspace"
  | "assignments"
  | "contests"
  | "templates"
  | "discussions"
  | "overview"
  | "classes"
  | "attendance"
  | "board"
  | "teachers"
  | "students"
  | "tokens"
  | "settings"
  | "orgs"
  | "governance"
  | "audit"
  | "health";

export interface SpaceNavItem {
  href: string;
  label: string;
  icon: NavIconKey;
  exact?: boolean;
  matchPrefix: string;
  relatedPrefixes?: readonly string[];
  featureFlag?: keyof PlatformFeatureFlags;
}

export interface RoleSpaceDefinition {
  id: RoleSpaceId;
  label: string;
  homeHref: string;
  items: readonly SpaceNavItem[];
}

export const ROLE_LABELS_ZH: Record<UserRole, string> = {
  student: "学生",
  teacher: "教师",
  org_admin: "机构管理员",
  super_admin: "超级管理员",
};

const ROLE_SPACE_ORDER: Record<UserRole, readonly RoleSpaceId[]> = {
  student: ["study"],
  teacher: ["study", "teach"],
  org_admin: ["org", "teach"],
  super_admin: ["admin", "org", "teach"],
};

const ROLE_SPACES: Record<RoleSpaceId, RoleSpaceDefinition> = {
  study: {
    id: "study",
    label: "学习空间",
    homeHref: "/dashboard",
    items: [
      { href: "/dashboard", label: "首页", icon: "home", exact: true, matchPrefix: "/dashboard" },
      { href: "/problems", label: "题库", icon: "problems", matchPrefix: "/problems" },
      { href: "/workspace", label: "在线编程", icon: "workspace", matchPrefix: "/workspace" },
      {
        href: "/assignments",
        label: "作业",
        icon: "assignments",
        matchPrefix: "/assignments",
        featureFlag: "assignmentsAndContests",
      },
      {
        href: "/contests",
        label: "比赛",
        icon: "contests",
        matchPrefix: "/contests",
        featureFlag: "assignmentsAndContests",
      },
      {
        href: "/templates",
        label: "代码模板",
        icon: "templates",
        matchPrefix: "/templates",
        featureFlag: "communityAndTemplates",
      },
      {
        href: "/discussions",
        label: "讨论区",
        icon: "discussions",
        matchPrefix: "/discussions",
        featureFlag: "communityAndTemplates",
      },
    ],
  },
  teach: {
    id: "teach",
    label: "教学空间",
    homeHref: "/teach",
    items: [
      { href: "/teach", label: "教学总览", icon: "overview", exact: true, matchPrefix: "/teach" },
      { href: "/teach/classes", label: "班级", icon: "classes", matchPrefix: "/teach/classes" },
      { href: "/teach/problems", label: "题库管理", icon: "problems", matchPrefix: "/teach/problems" },
      { href: "/teach/attendance", label: "课堂点名", icon: "attendance", matchPrefix: "/teach/attendance" },
      {
        href: "/teach/board",
        label: "教学看板",
        icon: "board",
        matchPrefix: "/teach/board",
        featureFlag: "teachingBoardLive",
      },
      {
        href: "/teach/assignments",
        label: "作业与比赛",
        icon: "assignments",
        matchPrefix: "/teach/assignments",
        relatedPrefixes: ["/teach/contests"],
        featureFlag: "assignmentsAndContests",
      },
    ],
  },
  org: {
    id: "org",
    label: "机构管理",
    homeHref: "/org",
    items: [
      { href: "/org", label: "机构总览", icon: "overview", exact: true, matchPrefix: "/org" },
      { href: "/org/teachers", label: "教师", icon: "teachers", matchPrefix: "/org/teachers" },
      { href: "/org/students", label: "学生", icon: "students", matchPrefix: "/org/students" },
      { href: "/org/classes", label: "班级", icon: "classes", matchPrefix: "/org/classes" },
      {
        href: "/org/import-tokens",
        label: "导入令牌",
        icon: "tokens",
        matchPrefix: "/org/import-tokens",
        featureFlag: "importApiTokens",
      },
      {
        href: "/org/settings",
        label: "设置与审计",
        icon: "settings",
        matchPrefix: "/org/settings",
        featureFlag: "orgLifecycleExports",
      },
    ],
  },
  admin: {
    id: "admin",
    label: "平台管理",
    homeHref: "/admin",
    items: [
      { href: "/admin", label: "平台总览", icon: "overview", exact: true, matchPrefix: "/admin" },
      { href: "/admin/orgs", label: "机构", icon: "orgs", matchPrefix: "/admin/orgs" },
      { href: "/admin/problems", label: "公共题库", icon: "problems", matchPrefix: "/admin/problems" },
      {
        href: "/admin/import-tokens",
        label: "导入令牌",
        icon: "tokens",
        matchPrefix: "/admin/import-tokens",
        featureFlag: "importApiTokens",
      },
      {
        href: "/admin/governance",
        label: "公开审核",
        icon: "governance",
        matchPrefix: "/admin/governance",
        featureFlag: "problemGovernance",
      },
      {
        href: "/admin/audit",
        label: "审计日志",
        icon: "audit",
        matchPrefix: "/admin/audit",
        featureFlag: "orgLifecycleExports",
      },
      {
        href: "/admin/system",
        label: "系统健康",
        icon: "health",
        matchPrefix: "/admin/system",
        featureFlag: "systemAlertingOps",
      },
    ],
  },
};

export function getVisibleRoleSpaces(role: UserRole): RoleSpaceDefinition[] {
  return ROLE_SPACE_ORDER[role].map((id) => {
    const def = ROLE_SPACES[id];
    return {
      ...def,
      items: def.items.filter((item) => !item.featureFlag || isFeatureEnabled(item.featureFlag)),
    };
  });
}

export function resolveActiveSpace(pathname: string, role: UserRole): RoleSpaceId {
  const visible = getVisibleRoleSpaces(role);
  const visibleIds = new Set(visible.map((s) => s.id));
  if ((pathname === "/admin" || pathname.startsWith("/admin/")) && visibleIds.has("admin")) {
    return "admin";
  }
  if ((pathname === "/org" || pathname.startsWith("/org/")) && visibleIds.has("org")) {
    return "org";
  }
  if ((pathname === "/teach" || pathname.startsWith("/teach/")) && visibleIds.has("teach")) {
    return "teach";
  }
  if (
    visibleIds.has("study") &&
    (pathname === "/dashboard" ||
      pathname.startsWith("/dashboard/") ||
      pathname === "/problems" ||
      pathname.startsWith("/problems/") ||
      pathname === "/workspace" ||
      pathname.startsWith("/workspace/") ||
      pathname === "/assignments" ||
      pathname.startsWith("/assignments/") ||
      pathname === "/contests" ||
      pathname.startsWith("/contests/") ||
      pathname === "/templates" ||
      pathname.startsWith("/templates/") ||
      pathname === "/discussions" ||
      pathname.startsWith("/discussions/") ||
      pathname === "/live" ||
      pathname.startsWith("/live/"))
  ) {
    return "study";
  }
  return visible[0]?.id ?? "study";
}

export function isNavItemActive(pathname: string, item: SpaceNavItem): boolean {
  if (item.exact) {
    return pathname === item.href;
  }
  const matches = (prefix: string) => pathname === prefix || pathname.startsWith(`${prefix}/`);
  return matches(item.matchPrefix) || Boolean(item.relatedPrefixes?.some(matches));
}
