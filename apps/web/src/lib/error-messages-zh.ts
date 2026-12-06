const ERROR_CODE_MAP: Record<string, string> = {
  INVALID_CREDENTIALS: "用户名或密码错误",
  ORG_INACTIVE: "所属机构已停用或暂停服务",
  UNAUTHENTICATED: "登录状态已过期，请重新登录",
  FORBIDDEN: "无权执行该操作",
  INVALID_CURRENT_PASSWORD: "当前密码不正确",
  PASSWORD_UNCHANGED: "新密码不能与当前密码相同",
  INVALID_CHECKIN_CODE: "签到码不正确",
  SESSION_CLOSED: "当前点名已结束",
  SESSION_EXPIRED: "签到时间已截止",
  INVALID_ACTING_ORG_ID: "目标机构无效，请重新选择",
  NOT_FOUND: "未找到目标资源",
};

const EXACT_ERROR_MAP: Record<string, string> = {
  "Invalid username or password": "用户名或密码错误",
  "Invalid credentials": "用户名或密码错误",
  "Account is disabled": "账号已被停用，请联系管理员",
  "User account is disabled": "账号已被停用，请联系管理员",
  "Organization is not active": "所属机构已停用或暂停服务",
  "Organization is suspended": "所属机构已暂停服务",
  "Organization is archived": "所属机构已归档",
  "Organization not found": "未找到目标机构",
  "Authentication required": "请先登录",
  "Session expired or invalid": "登录状态已过期，请重新登录",
  "Not authenticated": "登录已失效，请重新登录",
  Forbidden: "无权执行该操作",
  "Insufficient permissions": "权限不足",
  "Insufficient permissions for this resource": "权限不足，无法访问该资源",
  "Super Admin role required": "需要超级管理员权限",
  "Current password is incorrect": "当前密码不正确",
  "New password must differ from the current password": "新密码不能与当前密码相同",
  "Password must not be blank": "密码不能为空",
  "Invalid check-in code": "签到码不正确",
  "Attendance session is closed": "当前点名已结束",
  "Attendance check-in window has expired": "签到时间已截止",
  "Check-in window has closed": "签到时间已截止",
  "Only students may check into attendance sessions": "仅学生账号可参与课堂签到",
  "Check-in code must be 4 to 6 ASCII digits": "签到码须为 4 至 6 位数字",
  "Too many requests": "操作过于频繁，请稍后再试",
  "Network error": "网络连接失败，请稍后重试",
  "Resource not found": "未找到目标资源",
};

export function localizeApiError(
  message: string | null | undefined,
  fallback = "操作失败，请稍后重试",
  code?: string | null,
): string {
  const trimmed = message?.trim() ?? "";

  if (trimmed && EXACT_ERROR_MAP[trimmed]) {
    return EXACT_ERROR_MAP[trimmed];
  }

  if (trimmed) {
    const lower = trimmed.toLowerCase();
    if (
      lower.includes("invalid username") ||
      lower.includes("invalid password") ||
      lower.includes("invalid credentials")
    ) {
      return "用户名或密码错误";
    }
    if (lower.includes("current password is incorrect")) {
      return "当前密码不正确";
    }
    if (lower.includes("differ from the current password")) {
      return "新密码不能与当前密码相同";
    }
    if (lower.includes("password must be at least")) {
      return "新密码长度不符合要求";
    }
    if (lower.includes("password must be at most")) {
      return "新密码长度超出限制";
    }
    if (lower.includes("organization is not active") || lower.includes("suspended")) {
      return "所属机构已暂停服务";
    }
    if (lower.includes("archived")) {
      return "所属机构或班级已归档";
    }
    if (lower.includes("disabled")) {
      return "账号已被停用，请联系管理员";
    }
    if (lower.includes("check-in code") || lower.includes("checkin code")) {
      return "签到码无效或已过期";
    }
    if (lower.includes("check-in window") || lower.includes("session is closed")) {
      return "当前点名已结束或已过签到时间";
    }
    if (
      lower.includes("expired") ||
      lower.includes("unauthorized") ||
      lower.includes("not authenticated") ||
      lower.includes("authentication required")
    ) {
      return "登录状态已过期，请重新登录";
    }
    if (lower.includes("failed to fetch") || lower.includes("network")) {
      return "网络连接异常，请检查网络后重试";
    }
    if (/[\u4e00-\u9fff]/.test(trimmed)) {
      return trimmed;
    }
  }

  if (code && ERROR_CODE_MAP[code]) {
    return ERROR_CODE_MAP[code];
  }

  return fallback;
}
