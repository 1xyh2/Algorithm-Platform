export type UserRole = "super_admin" | "org_admin" | "teacher" | "student";
export type UserStatus = "active" | "disabled";
export type OrgStatus = "active" | "suspended" | "archived";
export type ClassStatus = "active" | "archived";

export interface UserSummary {
  id: number;
  org_id: number | null;
  org_name: string | null;
  username: string;
  display_name: string;
  role: UserRole;
  status: UserStatus;
  must_change_password: boolean;
  avatar_url: string | null;
  preferred_language: string;
  bio: string | null;
}

export interface ActingOrg {
  id: number;
  name: string;
  slug: string;
  timezone: string;
  status: OrgStatus;
}

export interface OrganizationSummary extends ActingOrg {
  max_students: number | null;
  max_teachers: number | null;
  max_classes: number | null;
  max_storage_bytes: number | null;
  max_daily_judge_submissions: number | null;
  max_concurrent_submissions: number | null;
  max_low_inflight: number | null;
  storage_used_bytes: number;
}

export interface OrganizationDetail extends OrganizationSummary {
  students_count: number;
  teachers_count: number;
  classes_count: number;
  active_judge_inflight: number;
  active_low_inflight: number;
}

export interface OrganizationQuotas {
  org_id: number;
  org_name: string;
  org_slug: string;
  org_status: OrgStatus;
  max_students: number | null;
  max_teachers: number | null;
  max_classes: number | null;
  max_storage_bytes: number | null;
  max_concurrent_submissions: number | null;
  max_low_inflight: number | null;
  students_count: number;
  teachers_count: number;
  classes_count: number;
  storage_used_bytes: number;
  active_judge_inflight: number;
  active_low_inflight: number;
}

export interface UpdateOrganizationQuotasPayload {
  max_students?: number | null;
  max_teachers?: number | null;
  max_classes?: number | null;
  max_storage_bytes?: number | null;
  max_concurrent_submissions?: number | null;
  max_low_inflight?: number | null;
}

export interface OrganizationStatusTransition {
  organization: OrganizationSummary;
  previous_status: OrgStatus;
  status: OrgStatus;
  revoked_sessions: number;
  revoked_users: number;
  cancelled_testcase_gen_jobs: number;
  published_lifecycle_event: boolean;
}

export type OrgExportStatus = "queued" | "running" | "ready" | "failed" | "expired";

export interface OrgExportSummary {
  id: number;
  public_id: string;
  org_id: number;
  requested_by: number;
  requested_by_username: string | null;
  status: OrgExportStatus;
  size_bytes: number | null;
  sha256: string | null;
  error_message: string | null;
  expires_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
}

export interface OrgExportListResponse {
  items: OrgExportSummary[];
}

export interface AuditLogItem {
  id: number;
  actor_user_id: number;
  actor_username: string | null;
  actor_display_name: string | null;
  actor_role: string;
  acting_org_id: number | null;
  acting_org_name: string | null;
  acting_org_slug: string | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  summary_json: Record<string, unknown>;
  ip_address: string | null;
  user_agent: string | null;
  created_at: string;
}

export interface AuditLogListResponse {
  items: AuditLogItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface LoginResponse {
  user: UserSummary;
  home_path: string;
}

export interface MeResponse {
  user: UserSummary;
  home_path: string;
  effective_org_id: number | null;
  is_acting_org: boolean;
  acting_org: ActingOrg | null;
}

export interface ChangePasswordResponse {
  status: string;
  user: UserSummary;
  home_path: string;
  revoked_sessions: number;
}

export interface AdminContextResponse {
  actor_user_id: number;
  organization_count: number;
  user_count: number;
  acting_org: ActingOrg | null;
}

export interface OrgContextResponse {
  organization: ActingOrg;
  actor_user_id: number;
  actor_role: UserRole;
  is_acting_org: boolean;
  member_count: number;
}

export interface TeachContextResponse {
  organization: ActingOrg;
  actor_user_id: number;
  actor_role: UserRole;
  is_acting_org: boolean;
}

export interface MemberActionResponse {
  user_id: number;
  status: UserStatus;
  must_change_password: boolean;
  revoked_sessions: number;
}

export interface CredentialReceiptItem {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  temporary_password: string;
  must_change_password: boolean;
}

export interface CredentialReceipt extends CredentialReceiptItem {
  org_slug: string | null;
  class_name: string | null;
  credentials_csv: string;
}

export interface CreateOrganizationResponse {
  organization: OrganizationSummary;
  initial_admin: UserSummary;
  credential_receipt: CredentialReceipt;
}

export interface ProvisionedUserResponse {
  user: UserSummary;
  credential_receipt: CredentialReceipt;
}

export interface PasswordResetReceipt {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  status: UserStatus;
  must_change_password: boolean;
  revoked_sessions: number;
  temporary_password: string;
  credentials_csv: string;
}

export interface ClassRef {
  id: number;
  name: string;
  status: ClassStatus;
}

export interface OrgUserDetail extends UserSummary {
  classes: ClassRef[];
}

export interface ClassTeacherMember {
  user_id: number;
  username: string;
  display_name: string;
  role: UserRole;
  status: UserStatus;
  is_lead: boolean;
  assigned_at: string;
}

export interface ClassStudentMember {
  user_id: number;
  username: string;
  display_name: string;
  status: UserStatus;
  enrolled_at: string;
}

export interface ClassDetail {
  id: number;
  org_id: number;
  name: string;
  status: ClassStatus;
  created_at: string;
  updated_at: string;
  teacher_count: number;
  student_count: number;
  teachers: ClassTeacherMember[];
  students: ClassStudentMember[];
}

export interface BulkImportErrorItem {
  row_number: number;
  username: string | null;
  reason: string;
}

export interface BulkStudentImportResponse {
  class_id: number;
  class_name: string;
  total_rows: number;
  created_count: number;
  failed_count: number;
  created: CredentialReceiptItem[];
  failed: BulkImportErrorItem[];
  credentials_csv: string | null;
}

export type ProblemVisibility = "private" | "org_only" | "platform_public";
export type ProblemStatus = "draft" | "published" | "archived";
export type ProblemDifficulty = "easy" | "medium" | "hard";
export type SourcePlatform = "luogu" | "codeforces" | "atcoder" | "local";
export type TestBundleProvenance = "manual" | "imported" | "ai_generated";
export type TranslationSource = "ai_deepseek" | "manual";
export type StatementLanguage = "zh" | "en" | "ja";
export type ImportTokenScope = "problems:import";
export type ImportTokenStatus = "active" | "expired" | "revoked";
export type UserProblemStatus = "ac" | "attempted" | "unattempted";
export type CheckerMode = "standard" | "float_tolerance" | "custom_spj";
export type ImportConflictPolicy = "skip" | "update_statement";
export type ImportItemStatus = "created" | "updated" | "skipped" | "failed";

export interface TopicTagSummary {
  id: number;
  parent_id: number | null;
  slug: string;
  name: string;
  aliases: string[];
  sort_order: number;
}

export interface MediaAssetUploadResponse {
  public_id: string;
  url: string;
  mime_type: string;
  size_bytes: number;
  status: string;
}

export interface ProblemSample {
  input: string;
  output: string;
  explanation?: string | null;
}

export interface ProblemStatementPayload {
  lang: string;
  title: string;
  description_md: string;
  input_format_md: string;
  output_format_md: string;
  constraints_and_hints_md: string;
  samples: ProblemSample[];
  is_original?: boolean;
  translation_source?: TranslationSource | null;
}

export interface ProblemStatement extends ProblemStatementPayload {
  id: number;
  is_original?: boolean;
  is_stale?: boolean;
  translation_source?: TranslationSource | null;
  translated_by?: number | null;
}

export interface LanguageLimitOverride {
  time_limit_ms?: number | null;
  memory_limit_kb?: number | null;
}

export interface EffectiveLimit {
  time_limit_ms: number;
  memory_limit_kb: number;
}

export interface TestBundleSummary {
  id: number;
  bundle_id: string;
  version: number;
  provenance: TestBundleProvenance;
  checker_type: CheckerMode | string;
  checker_config?: Record<string, unknown> | null;
  testcase_count: number;
  total_size_bytes: number;
  manifest_sha256: string;
  verified_by?: number | null;
  verified_by_username?: string | null;
  verified_at?: string | null;
  created_at: string;
}

export interface TestBundleCaseInfo {
  case_id: string;
  subtask_id?: string | null;
  input_file: string;
  output_file: string;
  input_sha256: string;
  output_sha256: string;
}

export interface TestBundleSubtaskInfo {
  subtask_id: string;
  max_score: number;
}

export interface TestBundleDetail extends TestBundleSummary {
  problem_id: number;
  problem_code: string;
  storage_path: string;
  active_test_bundle_id: number;
  cases: TestBundleCaseInfo[];
  subtasks: TestBundleSubtaskInfo[];
}

export interface TestBundleListResponse {
  problem_id: number;
  problem_code: string;
  active_test_bundle_id: number | null;
  items: TestBundleSummary[];
}

export interface ProblemImportItemReport {
  index: number;
  source_platform: string | null;
  external_id: string | null;
  title: string | null;
  status: ImportItemStatus;
  problem_id: number | null;
  problem_code: string | null;
  statement_language?: string | null;
  translation_stale?: boolean;
  auto_generate_tests?: boolean;
  auto_translate?: boolean;
  has_test_bundle: boolean;
  bundle_version: number | null;
  warnings: string[];
  error_code: string | null;
  error: string | null;
}

export interface ProblemImportReport {
  schema_version: string;
  on_conflict: ImportConflictPolicy;
  total: number;
  created: number;
  updated: number;
  skipped: number;
  failed: number;
  warnings: string[];
  items: ProblemImportItemReport[];
  imported_at: string;
}

export interface ImportApiTokenSummary {
  id: number;
  org_id: number | null;
  created_by: number;
  created_by_username: string | null;
  name: string;
  token_prefix: string;
  scope: ImportTokenScope;
  default_visibility: ProblemVisibility;
  status: ImportTokenStatus;
  expires_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  revoked_by: number | null;
  created_at: string;
}

export interface ImportApiTokenCreatedResponse extends ImportApiTokenSummary {
  token: string;
}

export interface ImportApiTokenListResponse {
  items: ImportApiTokenSummary[];
}

export type TestcaseGenMode = "ai_auto" | "manual_generator" | "manual_inputs";

export type TestcaseGenStatus =
  | "queued"
  | "analyzing"
  | "generating_solution"
  | "verifying_samples"
  | "generating_inputs"
  | "cross_checking"
  | "generating_outputs"
  | "materializing"
  | "succeeded"
  | "halted_spj_required"
  | "failed"
  | "cancelled";

export interface ManualInputItem {
  case_id: string;
  content: string;
}

export interface TriggerTestcaseGenPayload {
  mode: TestcaseGenMode;
  target_case_count?: number;
  generator_code?: string;
  generator_lang?: string;
  solution_code?: string;
  solution_lang?: string;
  manual_inputs?: ManualInputItem[];
}

export interface TestcaseGenJobDetail {
  id: number;
  job_uuid: string;
  problem_id: number;
  problem_code: string;
  problem_status: ProblemStatus;
  org_id: number | null;
  triggered_by: number;
  triggered_by_username: string | null;
  mode: TestcaseGenMode;
  status: TestcaseGenStatus;
  target_case_count: number;
  repair_attempts: number;
  judge_batch_job_id: string | null;
  result_bundle_id: number | null;
  generator_code: string | null;
  generator_lang: string | null;
  solution_code: string | null;
  solution_lang: string | null;
  brute_force_code: string | null;
  brute_force_lang: string | null;
  staging_rel_path: string | null;
  diagnostic_log: string | null;
  error_code: string | null;
  error_message: string | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface TestcaseGenJobListResponse {
  problem_id: number;
  problem_code: string;
  problem_status: ProblemStatus;
  llm_configured: boolean;
  items: TestcaseGenJobDetail[];
}

export type TranslationStatusValue =
  | "idle"
  | "queued"
  | "running"
  | "succeeded"
  | "warning_draft"
  | "failed";

export type TranslationTrigger = "manual" | "auto_import";

export interface TranslationStatusResponse {
  problem_id: number;
  problem_code: string;
  status: TranslationStatusValue;
  job_id: string | null;
  source_lang: string | null;
  target_lang: string;
  trigger: TranslationTrigger | null;
  llm_configured: boolean;
  has_zh_translation: boolean;
  zh_is_stale: boolean;
  zh_translation_source: TranslationSource | null;
  translation_warnings: string[];
  retry_used: boolean;
  model: string | null;
  error_code: string | null;
  error_message: string | null;
  updated_at: string | null;
}

export interface ProblemListItem {
  id: number;
  problem_code: string;
  title: string;
  available_langs: string[];
  original_lang?: string | null;
  has_zh_translation?: boolean;
  translation_stale?: boolean;
  visibility: ProblemVisibility;
  status: ProblemStatus;
  origin_org_id: number | null;
  created_by: number;
  source_platform: string | null;
  external_id: string | null;
  source_url: string | null;
  source_difficulty: string | null;
  difficulty: ProblemDifficulty;
  contest_series: string | null;
  contest_year: number | null;
  time_limit_ms: number;
  memory_limit_kb: number;
  strict_limits: boolean;
  has_test_bundle: boolean;
  active_test_bundle_id: number | null;
  submission_count: number;
  accepted_count: number;
  user_status?: UserProblemStatus;
  tags: TopicTagSummary[];
  created_at: string;
  updated_at: string;
}

export interface ProblemListResponse {
  items: ProblemListItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface ProblemDetail extends ProblemListItem {
  active_bundle_id?: number | null;
  language_limit_overrides: Record<string, LanguageLimitOverride> | null;
  effective_limits: Record<string, EffectiveLimit>;
  statements: ProblemStatement[];
  active_test_bundle: TestBundleSummary | null;
}

export interface ProblemCreatePayload {
  visibility: ProblemVisibility;
  difficulty: ProblemDifficulty;
  source_platform?: SourcePlatform | null;
  external_id?: string | null;
  source_url?: string | null;
  source_difficulty?: string | null;
  contest_series?: string | null;
  contest_year?: number | null;
  time_limit_ms: number;
  memory_limit_kb: number;
  strict_limits: boolean;
  language_limit_overrides?: Record<string, LanguageLimitOverride> | null;
  tag_ids: number[];
  statements: ProblemStatementPayload[];
}

export type ProblemUpdatePayload = Partial<ProblemCreatePayload> & {
  status?: ProblemStatus;
};

export type SystemSubsystemStatus = "ok" | "warn" | "critical" | "error";
export type SystemAlertSeverity = "critical" | "warn";
export type SystemAlertStatus = "firing" | "ok";
export type SystemBackupStatus = "ok" | "stale" | "missing" | "invalid";
export type AlertWebhookFormat = "json" | "slack" | "feishu" | "dingtalk" | "wecom";

export interface MysqlHealthSummary {
  up: boolean;
  status: SystemSubsystemStatus;
  latency_ms: number | null;
  threads_connected: number | null;
  max_connections: number | null;
  connection_usage_pct: number | null;
  error: string | null;
}

export interface RedisCacheHealthSummary {
  up: boolean;
  status: SystemSubsystemStatus;
  latency_ms: number | null;
  used_memory_bytes: number | null;
  maxmemory_bytes: number | null;
  memory_usage_pct: number | null;
  evicted_keys: number | null;
  evicted_keys_delta: number;
  error: string | null;
}

export interface RedisStreamStatsSummary {
  stream: string;
  length: number;
  pending: number;
  lag: number;
  backlog: number;
  oldest_pending_age_seconds: number;
}

export interface RedisMqHealthSummary {
  up: boolean;
  status: SystemSubsystemStatus;
  latency_ms: number | null;
  used_memory_bytes: number | null;
  maxmemory_bytes: number | null;
  memory_usage_pct: number | null;
  dlq_length: number;
  dlq_delta: number;
  streams: Record<string, RedisStreamStatsSummary>;
  error: string | null;
}

export interface JudgeLanguageSummary {
  id: string;
  name: string;
  compiler: string | null;
  runtime: string | null;
}

export interface JudgeEngineHealthSummary {
  up: boolean;
  ready: boolean;
  sandbox_ok: boolean;
  status: SystemSubsystemStatus;
  latency_ms: number | null;
  languages: JudgeLanguageSummary[];
  submissions_5m_total: number;
  submissions_5m_se: number;
  se_rate_5m_pct: number;
  dependencies: Record<string, unknown>;
  error: string | null;
}

export interface ApiWorkerHealthSummary {
  up: boolean;
  ready: boolean;
  status: SystemSubsystemStatus;
  latency_ms: number | null;
  heartbeat_age_seconds: number | null;
  heartbeat_max_age_seconds: number;
  last_heartbeat_at: string | null;
  dependencies: Record<string, unknown>;
  error: string | null;
}

export interface DiskUsageHealthSummary {
  path: string;
  status: SystemSubsystemStatus;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  usage_pct: number;
  error: string | null;
}

export interface BackupFreshnessSummary {
  exists: boolean;
  alert_enabled: boolean;
  max_age_hours: number;
  status: SystemBackupStatus;
  last_success_at: string | null;
  age_hours: number | null;
  snapshot_id: string | null;
  error: string | null;
}

export interface SystemAlertItem {
  rule: string;
  title: string;
  severity: SystemAlertSeverity;
  status: SystemAlertStatus;
  summary: string;
  value: string;
  threshold: string;
  last_evaluated_at: string;
  last_fired_at: string | null;
  cooldown_active: boolean;
  cooldown_until: string | null;
}

export interface SystemAlertsOverview {
  source: "worker_snapshot" | "live_fallback";
  last_evaluated_at: string;
  interval_seconds: number;
  cooldown_seconds: number;
  firing_critical: number;
  firing_warn: number;
  total_rules: number;
  items: SystemAlertItem[];
}

export interface SystemWebhookConfigStatus {
  configured: boolean;
  format: AlertWebhookFormat;
}

export interface SystemHealthResponse {
  status: SystemSubsystemStatus;
  generated_at: string;
  subsystems: {
    mysql: MysqlHealthSummary;
    redis_cache: RedisCacheHealthSummary;
    redis_mq: RedisMqHealthSummary;
    judge_engine: JudgeEngineHealthSummary;
    api_worker: ApiWorkerHealthSummary;
    disk: DiskUsageHealthSummary;
  };
  backup: BackupFreshnessSummary;
  alerts: SystemAlertsOverview;
  webhook: SystemWebhookConfigStatus;
}

export interface TestWebhookResponse {
  delivered: boolean;
  format: AlertWebhookFormat;
  status_code: number | null;
  attempts: number;
  sent_at: string;
  error: string | null;
}

export type PromotionRequestStatus = "pending" | "approved" | "rejected" | "withdrawn";
export type EditProposalStatus = "pending" | "applied" | "rejected" | "withdrawn";
export type EditProposalType = "statement" | "limits" | "tags" | "testdata_note" | "general";
export type DataIssueReasonCategory =
  | "wrong_output"
  | "invalid_input"
  | "time_limit"
  | "spj_needed"
  | "other";
export type DataIssueReportStatus = "open" | "downgraded" | "resolved" | "dismissed";

export interface PromotionRequestItem {
  id: number;
  problem_id: number;
  problem_code: string;
  problem_title: string;
  problem_status: ProblemStatus;
  problem_visibility: ProblemVisibility;
  origin_org_id: number;
  origin_org_name: string | null;
  origin_org_slug: string | null;
  requested_by: number;
  requested_by_username: string | null;
  status: PromotionRequestStatus;
  request_note: string | null;
  reviewed_by: number | null;
  reviewed_by_username: string | null;
  review_note: string | null;
  reviewed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface PromotionRequestListResponse {
  items: PromotionRequestItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface EditProposalItem {
  id: number;
  problem_id: number;
  problem_code: string;
  problem_title: string;
  origin_org_id: number;
  origin_org_name: string | null;
  origin_org_slug: string | null;
  proposed_by: number;
  proposed_by_username: string | null;
  status: EditProposalStatus;
  proposal_type: EditProposalType;
  summary: string;
  patch_json: Record<string, unknown>;
  reviewed_by: number | null;
  reviewed_by_username: string | null;
  review_note: string | null;
  reviewed_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface EditProposalListResponse {
  items: EditProposalItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface PracticeRejudgeResponse {
  problem_id: number;
  problem_code: string;
  bundle_id: string;
  bundle_version: number;
  queued_count: number;
  failed_count: number;
  submission_ids: number[];
}

export interface DataIssueReportItem {
  id: number;
  problem_id: number;
  problem_code: string;
  problem_title: string;
  problem_status: ProblemStatus;
  problem_visibility: ProblemVisibility;
  problem_origin_org_id: number | null;
  test_bundle_id: number;
  bundle_id: string | null;
  bundle_version: number | null;
  bundle_provenance: string | null;
  bundle_verified: boolean;
  submission_id: number;
  reporter_user_id: number;
  reporter_username: string | null;
  reporter_role: string | null;
  reporter_org_id: number | null;
  reason_category: DataIssueReasonCategory;
  description: string;
  status: DataIssueReportStatus;
  resolved_by: number | null;
  resolved_by_username: string | null;
  resolution_note: string | null;
  resolved_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface DataIssueReportCreateResponse extends DataIssueReportItem {
  auto_downgraded: boolean;
  distinct_open_student_reporters: number;
}

export interface DataIssueReportListResponse {
  items: DataIssueReportItem[];
  total: number;
  page: number;
  page_size: number;
}

const ROLE_RANK: Record<UserRole, number> = {
  student: 1,
  teacher: 2,
  org_admin: 3,
  super_admin: 4,
};

export const ROLE_LABELS: Record<UserRole, string> = {
  student: "Student",
  teacher: "Teacher",
  org_admin: "Org Admin",
  super_admin: "Super Admin",
};

export const ROLE_HOME_PATHS: Record<UserRole, string> = {
  student: "/dashboard",
  teacher: "/teach",
  org_admin: "/org",
  super_admin: "/admin",
};

export function roleHomePath(role: UserRole): string {
  return ROLE_HOME_PATHS[role];
}

export function hasRoleAtLeast(role: UserRole, minRole: UserRole): boolean {
  return ROLE_RANK[role] >= ROLE_RANK[minRole];
}

const SANITIZE_BASE_ORIGIN = "http://localhost.local";
const ASCII_CONTROL_CHAR_RE = /[\u0000-\u001F\u007F]/;
const DISALLOWED_NEXT_PATHNAMES = new Set(["/", "/login", "/change-password", "/403"]);

export function sanitizeNextPath(raw: string | null | undefined): string | null {
  if (!raw) {
    return null;
  }
  if (raw.includes("\\") || ASCII_CONTROL_CHAR_RE.test(raw)) {
    return null;
  }
  const trimmed = raw.trim();
  if (!trimmed.startsWith("/") || trimmed.startsWith("//")) {
    return null;
  }

  let parsed: URL;
  try {
    parsed = new URL(trimmed, SANITIZE_BASE_ORIGIN);
  } catch {
    return null;
  }

  if (
    parsed.origin !== SANITIZE_BASE_ORIGIN ||
    !parsed.pathname.startsWith("/") ||
    parsed.pathname.startsWith("//")
  ) {
    return null;
  }

  const normalizedPathname = parsed.pathname.replace(/\/+$/, "") || "/";
  if (DISALLOWED_NEXT_PATHNAMES.has(normalizedPathname)) {
    return null;
  }

  return `${parsed.pathname}${parsed.search}${parsed.hash}`;
}
