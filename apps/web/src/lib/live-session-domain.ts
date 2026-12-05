import {
  normalizeAnnotationColor,
  type AnnotationColor,
  type RemoteAnnotation,
} from "./workspace-seams.ts";

export const LIVE_WS_PROTOCOL_VERSION = 1;
export const MAX_GRID_SUBSCRIBE_IDS = 12;
export const MAX_ACTIVE_SHARES_PER_SESSION = 60;
export const DEFAULT_SHARE_CADENCE_MS = 500;
export const FOCUSED_SHARE_CADENCE_MS = 150;
export const TAKEOVER_LEASE_TTL_SECONDS = 60;
export const TAKEOVER_HEARTBEAT_INTERVAL_MS = 15_000;
export const TAKEOVER_EDIT_THROTTLE_MS = 120;
export const TYPING_ACTIVITY_WINDOW_MS = 8_000;
export const RECONNECT_BACKOFF_SCHEDULE_MS = [1000, 2000, 4000, 8000] as const;

export const WS_CLOSE_UNAUTHENTICATED = 4401;
export const WS_CLOSE_FORBIDDEN = 4403;
export const WS_CLOSE_NOT_FOUND = 4404;
export const WS_CLOSE_SLOW_CONSUMER = 4408;

export type StageMode = "idle" | "whiteboard" | "showcase_code" | "split";
export type RoleInSession = "teacher" | "student";
export type BoardWorkspaceMode = "grid" | "whiteboard" | "split";
export type GridFilterMode = "all" | "hand_raised" | "not_ac" | "typing";
export type GridScaleMode = "empty" | "single" | "grid_3x2" | "grid_4x3";
export type WsConnectionStatus =
  | "idle"
  | "connecting"
  | "connected"
  | "reconnecting"
  | "closed";

export interface LiveSessionMeta {
  id: number;
  public_id: string;
  org_id: number;
  class_id: number;
  class_name: string;
  title: string | null;
  status: "active" | "ended";
  started_at: string;
}

export interface LiveCursorPosition {
  line: number;
  column: number;
}

export interface LiveCodeSnapshot {
  student_id: number | null;
  code: string;
  language: string;
  file_name: string | null;
  problem_code: string | null;
  cursor: LiveCursorPosition | null;
  revision: number;
  updated_at: string | null;
}

export interface LiveAnnotation {
  id: string;
  line: number;
  end_line: number;
  column: number | null;
  end_column: number | null;
  message: string;
  color: AnnotationColor;
  author_id: number | null;
  author_name: string | null;
  updated_at: string | null;
}

export interface LiveTakeoverLease {
  student_id: number;
  teacher_id: number;
  teacher_conn_id: string | null;
  teacher_name: string;
  revision: number;
  acquired_at: string | null;
  expires_at: string;
}

export interface LiveStageCustomRun {
  job_id: string;
  status: string;
  language: string;
  stdout: string;
  stderr: string;
  compile_output: string;
  time_ms: number | null;
  memory_kb: number | null;
  exit_code: number | null;
  student_id: number | null;
  anonymous: boolean;
  student_display_label: string | null;
  stage_version: number;
  updated_at: string | null;
}

export interface LiveRosterShare {
  student_id: number;
  username: string;
  display_name: string;
  status: "active" | "reconnecting";
  hand_raised: boolean;
  hand_raised_at: string | null;
  language: string;
  file_name: string | null;
  problem_code: string | null;
  latest_verdict: string | null;
  revision: number;
  started_at: string | null;
  updated_at: string | null;
  last_code_at: string | null;
  disconnected_at: string | null;
  takeover: LiveTakeoverLease | null;
}

export interface LiveBroadcastStage {
  mode: StageMode;
  student_id: number | null;
  student_username: string | null;
  student_display_name: string | null;
  anonymous: boolean;
  student_display_label: string | null;
  code_snapshot: LiveCodeSnapshot | null;
  annotations: LiveAnnotation[];
  custom_run: LiveStageCustomRun | null;
  stage_version: number;
  updated_at: string | null;
}

export interface LiveWhiteboardPageSummary {
  id: string;
  title: string;
  order: number;
}

export interface LiveWhiteboardViewport {
  page_id: string;
  scrollX: number;
  scrollY: number;
  zoom: number;
  updated_at: string | null;
  teacher_id: number | null;
}

export interface LiveWhiteboardState {
  pointer?: { page_id: string; x: number; y: number; visible: boolean };
  active_page_id: string;
  pages: LiveWhiteboardPageSummary[];
  elements: Record<string, unknown>[];
  files: Record<string, unknown>;
  page_version: number;
  viewport: LiveWhiteboardViewport;
}

export interface StudentShareInvite {
  teacher_id: number;
  teacher_name: string;
  message: string | null;
  received_at: string;
}

export interface StudentForceStopNotice {
  teacher_name: string;
  reason: string;
  received_at: string;
}

export interface StudentSelfState {
  sharing: boolean;
  share_status: "active" | "reconnecting" | null;
  shared_file_key: string | null;
  pending_share_file_key: string | null;
  pending_stop_on_reconnect: boolean;
  pending_stop_via_reclaim: boolean;
  hand_raised: boolean;
  cadence_ms: number;
  under_takeover: boolean;
  takeover: LiveTakeoverLease | null;
  annotations: LiveAnnotation[];
  pending_invite: StudentShareInvite | null;
  last_force_stop: StudentForceStopNotice | null;
}

export interface TeacherSelfState {
  conn_id: string | null;
  focused_student_id: number | null;
  grid_subscribed_ids: number[];
}

export interface LiveTakeoverEditEvent {
  student_id: number;
  teacher_id: number;
  teacher_name: string;
  code: string;
  language: string;
  cursor: LiveCursorPosition | null;
  revision: number;
  updated_at: string | null;
}

export interface LiveProtocolError {
  code: string;
  message: string;
  ref_type: string | null;
  holder: LiveTakeoverLease | null;
}

export interface LiveSessionClientState {
  connectionStatus: WsConnectionStatus;
  closeCode: number | null;
  closeReason: string | null;
  examModeBlocked: boolean;
  ended: boolean;
  endReason: string | null;
  roleInSession: RoleInSession | null;
  session: LiveSessionMeta | null;
  stage: LiveBroadcastStage;
  whiteboard: LiveWhiteboardState;
  pendingPageCommand: WhiteboardPageCommand | null;
  rosterByStudentId: Record<number, LiveRosterShare>;
  codeByStudentId: Record<number, LiveCodeSnapshot>;
  annotationsByStudentId: Record<number, LiveAnnotation[]>;
  lastTypingAtByStudentId: Record<number, number>;
  teacherSelf: TeacherSelfState;
  studentSelf: StudentSelfState;
  stateSyncGeneration: number;
  shareGeneration: number;
  lastRemoteEditRevision: number;
  lastTakeoverEdit: LiveTakeoverEditEvent | null;
  lastError: LiveProtocolError | null;
}

export interface LiveServerEnvelope {
  v: number;
  type: string;
  seq: number;
  ts: string | null;
  payload: Record<string, unknown>;
}

export type WhiteboardPageCommand =
  | { kind: "create" }
  | { kind: "select" | "delete"; pageId: string };

export type LiveSessionAction =
  | { kind: "local.wb_page_sent"; command: WhiteboardPageCommand }
  | { kind: "ws.connecting" }
  | { kind: "ws.open" }
  | { kind: "ws.reconnecting"; closeCode?: number | null; closeReason?: string | null }
  | { kind: "ws.closed"; closeCode: number | null; closeReason: string | null }
  | { kind: "server.frame"; frame: LiveServerEnvelope }
  | { kind: "local.share_start"; fileKey: string }
  | {
      kind: "local.share_stopped";
      pendingStopOnReconnect?: boolean;
      viaTakeoverReclaim?: boolean;
    }
  | {
      kind: "local.takeover_reclaimed";
      stopSharing: boolean;
      pendingStopOnReconnect?: boolean;
    }
  | { kind: "local.dismiss_invite" }
  | { kind: "local.clear_error" }
  | { kind: "local.set_hand_raised"; raised: boolean }
  | { kind: "local.reset" };

export interface FocusSyncKey {
  publicId: string;
  stateSyncGeneration: number;
  studentId: number | null;
}

export interface ClampedLineAnnotationIndex {
  annotationsByLine: Map<number, LiveAnnotation[]>;
  annotationsEndingAt: Map<number, LiveAnnotation[]>;
}

export interface GridViewResult {
  scaleMode: GridScaleMode;
  filtered: LiveRosterShare[];
  page: number;
  totalPages: number;
  visibleItems: LiveRosterShare[];
  visibleStudentIds: number[];
  counts: {
    all: number;
    hand_raised: number;
    not_ac: number;
    typing: number;
  };
}

export type CodeTokenKind = "plain" | "kw" | "type" | "num" | "str" | "com" | "fn";

export interface CodeToken {
  kind: CodeTokenKind;
  text: string;
}

const ANON_LABEL_PATTERN = /^Student #[0-9]+$/;

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asString(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function asPositiveInt(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value > 0 ? value : null;
}

function parseStageMode(value: unknown): StageMode {
  if (
    value === "idle" ||
    value === "whiteboard" ||
    value === "showcase_code" ||
    value === "split"
  ) {
    return value;
  }
  return "idle";
}

function parseCursor(raw: unknown): LiveCursorPosition | null {
  const rec = asRecord(raw);
  if (!rec) {
    return null;
  }
  const line = asPositiveInt(rec.line);
  const column = asPositiveInt(rec.column) ?? 1;
  if (line === null) {
    return null;
  }
  return { line, column };
}

function parseAnnotation(raw: unknown): LiveAnnotation | null {
  const rec = asRecord(raw);
  if (!rec) {
    return null;
  }
  const id = asString(rec.id)?.trim();
  const line = asPositiveInt(rec.line);
  const message = asString(rec.message);
  if (!id || line === null || message === null) {
    return null;
  }
  const endLineRaw = asPositiveInt(rec.end_line);
  return {
    id,
    line,
    end_line: endLineRaw !== null && endLineRaw >= line ? endLineRaw : line,
    column: asPositiveInt(rec.column),
    end_column: asPositiveInt(rec.end_column),
    message,
    color: normalizeAnnotationColor(asString(rec.color)),
    author_id: asPositiveInt(rec.author_id),
    author_name: asString(rec.author_name),
    updated_at: asString(rec.updated_at),
  };
}

function parseAnnotationsList(raw: unknown): LiveAnnotation[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  const out: LiveAnnotation[] = [];
  for (const item of raw) {
    const parsed = parseAnnotation(item);
    if (parsed) {
      out.push(parsed);
    }
  }
  return out;
}

function parseTakeoverLease(raw: unknown, fallbackStudentId?: number): LiveTakeoverLease | null {
  const rec = asRecord(raw);
  if (!rec) {
    return null;
  }
  const teacherId = asPositiveInt(rec.teacher_id);
  const expiresAt = asString(rec.expires_at);
  if (teacherId === null || !expiresAt) {
    return null;
  }
  const studentId = asPositiveInt(rec.student_id) ?? fallbackStudentId ?? 0;
  return {
    student_id: studentId,
    teacher_id: teacherId,
    teacher_conn_id: asString(rec.teacher_conn_id),
    teacher_name: asString(rec.teacher_name) || `Teacher #${teacherId}`,
    revision: asNumber(rec.revision) ?? 0,
    acquired_at: asString(rec.acquired_at),
    expires_at: expiresAt,
  };
}

function parseCodeSnapshot(raw: unknown): LiveCodeSnapshot | null {
  const rec = asRecord(raw);
  if (!rec) {
    return null;
  }
  return {
    student_id: asPositiveInt(rec.student_id),
    code: asString(rec.code) ?? "",
    language: asString(rec.language) || "cpp20",
    file_name: asString(rec.file_name),
    problem_code: asString(rec.problem_code),
    cursor: parseCursor(rec.cursor),
    revision: asNumber(rec.revision) ?? 0,
    updated_at: asString(rec.updated_at),
  };
}

function parseStageCustomRun(raw: unknown): LiveStageCustomRun | null {
  const rec = asRecord(raw);
  if (!rec) {
    return null;
  }
  return {
    job_id: asString(rec.job_id) ?? "",
    status: asString(rec.status) ?? "completed",
    language: asString(rec.language) ?? "",
    stdout: asString(rec.stdout) ?? "",
    stderr: asString(rec.stderr) ?? "",
    compile_output: asString(rec.compile_output) ?? "",
    time_ms: asNumber(rec.time_ms),
    memory_kb: asNumber(rec.memory_kb),
    exit_code: asNumber(rec.exit_code),
    student_id: asPositiveInt(rec.student_id),
    anonymous: Boolean(rec.anonymous),
    student_display_label: asString(rec.student_display_label),
    stage_version: asNumber(rec.stage_version) ?? 0,
    updated_at: asString(rec.updated_at),
  };
}

function parseStage(raw: unknown): LiveBroadcastStage {
  const rec = asRecord(raw);
  if (!rec) {
    return createDefaultStage();
  }
  return {
    mode: parseStageMode(rec.mode),
    student_id: asPositiveInt(rec.student_id),
    student_username: asString(rec.student_username),
    student_display_name: asString(rec.student_display_name),
    anonymous: Boolean(rec.anonymous),
    student_display_label: asString(rec.student_display_label),
    code_snapshot: parseCodeSnapshot(rec.code_snapshot),
    annotations: parseAnnotationsList(rec.annotations),
    custom_run: parseStageCustomRun(rec.custom_run),
    stage_version: asNumber(rec.stage_version) ?? 0,
    updated_at: asString(rec.updated_at),
  };
}

export function parseWhiteboardState(raw: unknown): LiveWhiteboardState {
  const rec = asRecord(raw);
  if (!rec) {
    return createDefaultWhiteboard();
  }
  const activePageId = asString(rec.active_page_id) || "page-1";
  const pages: LiveWhiteboardPageSummary[] = [];
  if (Array.isArray(rec.pages)) {
    for (const item of rec.pages) {
      const p = asRecord(item);
      const id = asString(p?.id);
      if (id) {
        pages.push({
          id,
          title: asString(p?.title) || id,
          order: asNumber(p?.order) ?? pages.length,
        });
      }
    }
  }
  const vpRec = asRecord(rec.viewport);
  return {
    active_page_id: activePageId,
    pages: pages.length > 0 ? pages : [{ id: "page-1", title: "Page 1", order: 0 }],
    elements: Array.isArray(rec.elements)
      ? rec.elements.filter((el): el is Record<string, unknown> => asRecord(el) !== null)
      : [],
    files: asRecord(rec.files) ?? {},
    page_version: asNumber(rec.page_version) ?? 0,
    viewport: {
      page_id: asString(vpRec?.page_id) || activePageId,
      scrollX: asNumber(vpRec?.scrollX) ?? 0,
      scrollY: asNumber(vpRec?.scrollY) ?? 0,
      zoom: asNumber(vpRec?.zoom) ?? 1,
      updated_at: asString(vpRec?.updated_at),
      teacher_id: asPositiveInt(vpRec?.teacher_id),
    },
  };
}

function parseRosterShare(
  raw: unknown,
  previous?: LiveRosterShare,
): LiveRosterShare | null {
  const rec = asRecord(raw);
  if (!rec) {
    return null;
  }
  const studentId = asPositiveInt(rec.student_id);
  if (studentId === null) {
    return null;
  }
  const hasTakeoverField = Object.prototype.hasOwnProperty.call(rec, "takeover");
  return {
    student_id: studentId,
    username: asString(rec.username) ?? previous?.username ?? `student_${studentId}`,
    display_name:
      asString(rec.display_name) ?? previous?.display_name ?? `Student #${studentId}`,
    status: rec.status === "reconnecting" ? "reconnecting" : "active",
    hand_raised:
      typeof rec.hand_raised === "boolean"
        ? rec.hand_raised
        : (previous?.hand_raised ?? false),
    hand_raised_at:
      rec.hand_raised_at !== undefined
        ? asString(rec.hand_raised_at)
        : (previous?.hand_raised_at ?? null),
    language: asString(rec.language) ?? previous?.language ?? "cpp20",
    file_name:
      rec.file_name !== undefined ? asString(rec.file_name) : (previous?.file_name ?? null),
    problem_code:
      rec.problem_code !== undefined
        ? asString(rec.problem_code)
        : (previous?.problem_code ?? null),
    latest_verdict:
      rec.latest_verdict !== undefined
        ? asString(rec.latest_verdict)
        : (previous?.latest_verdict ?? null),
    revision: asNumber(rec.revision) ?? previous?.revision ?? 0,
    started_at: asString(rec.started_at) ?? previous?.started_at ?? null,
    updated_at: asString(rec.updated_at) ?? previous?.updated_at ?? null,
    last_code_at:
      rec.last_code_at !== undefined
        ? asString(rec.last_code_at)
        : (previous?.last_code_at ?? null),
    disconnected_at:
      rec.disconnected_at !== undefined
        ? asString(rec.disconnected_at)
        : (previous?.disconnected_at ?? null),
    takeover: hasTakeoverField
      ? parseTakeoverLease(rec.takeover, studentId)
      : (previous?.takeover ?? null),
  };
}

export function createDefaultStage(): LiveBroadcastStage {
  return {
    mode: "idle",
    student_id: null,
    student_username: null,
    student_display_name: null,
    anonymous: false,
    student_display_label: null,
    code_snapshot: null,
    annotations: [],
    custom_run: null,
    stage_version: 0,
    updated_at: null,
  };
}

export function createDefaultWhiteboard(): LiveWhiteboardState {
  return {
    active_page_id: "page-1",
    pages: [{ id: "page-1", title: "Page 1", order: 0 }],
    elements: [],
    files: {},
    page_version: 0,
    viewport: {
      page_id: "page-1",
      scrollX: 0,
      scrollY: 0,
      zoom: 1,
      updated_at: null,
      teacher_id: null,
    },
  };
}

export function createInitialLiveSessionState(): LiveSessionClientState {
  return {
    connectionStatus: "idle",
    closeCode: null,
    closeReason: null,
    examModeBlocked: false,
    ended: false,
    endReason: null,
    roleInSession: null,
    session: null,
    stage: createDefaultStage(),
    whiteboard: createDefaultWhiteboard(),
    pendingPageCommand: null,
    rosterByStudentId: {},
    codeByStudentId: {},
    annotationsByStudentId: {},
    lastTypingAtByStudentId: {},
    teacherSelf: {
      conn_id: null,
      focused_student_id: null,
      grid_subscribed_ids: [],
    },
    studentSelf: {
      sharing: false,
      share_status: null,
      shared_file_key: null,
      pending_share_file_key: null,
      pending_stop_on_reconnect: false,
      pending_stop_via_reclaim: false,
      hand_raised: false,
      cadence_ms: DEFAULT_SHARE_CADENCE_MS,
      under_takeover: false,
      takeover: null,
      annotations: [],
      pending_invite: null,
      last_force_stop: null,
    },
    stateSyncGeneration: 0,
    shareGeneration: 0,
    lastRemoteEditRevision: 0,
    lastTakeoverEdit: null,
    lastError: null,
  };
}

export function parseServerEnvelope(rawText: string): LiveServerEnvelope | null {
  try {
    const parsed: unknown = JSON.parse(rawText);
    const rec = asRecord(parsed);
    if (!rec) {
      return null;
    }
    const version = asNumber(rec.v);
    const type = asString(rec.type);
    const seq = asNumber(rec.seq) ?? 0;
    const payload = asRecord(rec.payload) ?? {};
    if (version !== LIVE_WS_PROTOCOL_VERSION || !type) {
      return null;
    }
    return {
      v: version,
      type,
      seq,
      ts: asString(rec.ts),
      payload,
    };
  } catch {
    return null;
  }
}

export function isTerminalLiveCloseCode(closeCode: number | null): boolean {
  return (
    closeCode === 1000 ||
    closeCode === WS_CLOSE_UNAUTHENTICATED ||
    closeCode === WS_CLOSE_FORBIDDEN ||
    closeCode === WS_CLOSE_NOT_FOUND
  );
}

export function isExamModeApiError(status: number, code?: string | null): boolean {
  return status === 403 && code === "EXAM_MODE_ACTIVE";
}

export function computeReconnectDelayMs(attempt: number, randomUnit = 0.5): number {
  const safeAttempt = Math.max(0, Math.floor(attempt));
  const idx = Math.min(safeAttempt, RECONNECT_BACKOFF_SCHEDULE_MS.length - 1);
  const base = RECONNECT_BACKOFF_SCHEDULE_MS[idx];
  const clampedRandom = Math.min(1, Math.max(0, Number.isFinite(randomUnit) ? randomUnit : 0.5));
  return Math.round(base * (1 + clampedRandom * 0.25));
}

export function computeTakeoverRemainingSeconds(
  takeover: LiveTakeoverLease | null,
  nowMs: number,
): number {
  if (!takeover) {
    return 0;
  }
  const parsed = Date.parse(takeover.expires_at);
  if (Number.isNaN(parsed)) {
    return 0;
  }
  return Math.max(0, Math.ceil((parsed - nowMs) / 1000));
}

export function isTakeoverHeldBySelf(
  takeover: LiveTakeoverLease | null,
  myConnId: string | null,
  myUserId?: number | null,
): boolean {
  if (!takeover) {
    return false;
  }
  if (myConnId && takeover.teacher_conn_id) {
    return takeover.teacher_conn_id === myConnId;
  }
  if (typeof myUserId === "number" && myUserId > 0) {
    return takeover.teacher_id === myUserId;
  }
  return false;
}

export function formatStageDisplayLabel(stage: LiveBroadcastStage): string {
  if (stage.mode === "idle") {
    return "Waiting";
  }
  if (stage.mode === "whiteboard") {
    return "Live Whiteboard";
  }
  if (stage.anonymous) {
    const label = stage.student_display_label?.trim() ?? "";
    return ANON_LABEL_PATTERN.test(label) ? label : "Student #1";
  }
  return (
    stage.student_display_label?.trim() ||
    stage.student_display_name?.trim() ||
    (stage.student_id !== null ? `Student #${stage.student_id}` : "Student")
  );
}

export function getVisibleStageFileName(stage: LiveBroadcastStage): string | null {
  if (stage.anonymous) {
    return null;
  }
  const fileName = stage.code_snapshot?.file_name?.trim() ?? "";
  return fileName ? fileName : null;
}

export function resolveShareFileKey(
  activeFileKey: string | null,
  activeFileName: string | null,
): string | null {
  return activeFileKey ?? activeFileName ?? null;
}

export function shouldStopSharingOnFileChange(
  studentSelf: Pick<StudentSelfState, "sharing" | "under_takeover" | "shared_file_key">,
  activeFileKey: string | null,
  previousFileKey: string | null,
): { stop: boolean; viaTakeoverReclaim: boolean } {
  if (studentSelf.shared_file_key !== null) {
    const changed = activeFileKey !== studentSelf.shared_file_key;
    return {
      stop: changed,
      viaTakeoverReclaim: changed && studentSelf.under_takeover,
    };
  }
  if (studentSelf.sharing || studentSelf.under_takeover) {
    const changed = activeFileKey !== previousFileKey;
    return {
      stop: changed,
      viaTakeoverReclaim: changed && studentSelf.under_takeover,
    };
  }
  return { stop: false, viaTakeoverReclaim: false };
}

export function shouldApplyTakeoverEdit(params: {
  sharing: boolean;
  underTakeover: boolean;
  sharedFileKey: string | null;
  activeFileKey: string | null;
  editRevision: number;
  lastAppliedRevision: number;
}): boolean {
  if (
    !params.sharing ||
    !params.underTakeover ||
    params.sharedFileKey === null ||
    params.activeFileKey === null ||
    params.sharedFileKey !== params.activeFileKey
  ) {
    return false;
  }
  return params.editRevision > params.lastAppliedRevision;
}

export function computeEffectiveFocusedStudentId(params: {
  workspaceMode: BoardWorkspaceMode;
  focusedStudentId: number | null;
  stageStudentId: number | null;
  rosterByStudentId: Readonly<Record<number, LiveRosterShare>>;
}): number | null {
  if (params.workspaceMode === "whiteboard") {
    return null;
  }
  if (
    params.focusedStudentId !== null &&
    Boolean(params.rosterByStudentId[params.focusedStudentId])
  ) {
    return params.focusedStudentId;
  }
  if (params.workspaceMode === "split") {
    if (
      params.stageStudentId !== null &&
      Boolean(params.rosterByStudentId[params.stageStudentId])
    ) {
      return params.stageStudentId;
    }
    const first = Object.values(params.rosterByStudentId)[0];
    return first ? first.student_id : null;
  }
  return null;
}

export function shouldSendFocusSet(
  previous: FocusSyncKey | null,
  next: FocusSyncKey,
): boolean {
  if (next.stateSyncGeneration <= 0) {
    return false;
  }
  if (
    previous === null ||
    previous.publicId !== next.publicId ||
    previous.stateSyncGeneration !== next.stateSyncGeneration
  ) {
    return next.studentId !== null;
  }
  return previous.studentId !== next.studentId;
}

export function computeGridSubscribeStudentIds(
  workspaceMode: BoardWorkspaceMode,
  visibleStudentIds: readonly number[],
): number[] {
  if (workspaceMode !== "grid") {
    return [];
  }
  return visibleStudentIds.slice(0, MAX_GRID_SUBSCRIBE_IDS);
}

export function indexClampedAnnotations(
  annotations: readonly LiveAnnotation[],
  lineCount: number,
): ClampedLineAnnotationIndex {
  const annotationsByLine = new Map<number, LiveAnnotation[]>();
  const annotationsEndingAt = new Map<number, LiveAnnotation[]>();

  if (!Number.isInteger(lineCount) || lineCount <= 0 || annotations.length === 0) {
    return { annotationsByLine, annotationsEndingAt };
  }

  for (const ann of annotations) {
    const rawStart = ann.line;
    const rawEnd = ann.end_line;
    if (
      !Number.isFinite(rawStart) ||
      !Number.isFinite(rawEnd) ||
      rawStart > lineCount ||
      rawEnd < 1 ||
      rawEnd < rawStart
    ) {
      continue;
    }
    const clampedStart = Math.max(1, Math.min(lineCount, Math.floor(rawStart)));
    const clampedEnd = Math.max(clampedStart, Math.min(lineCount, Math.floor(rawEnd)));

    for (let lineNo = clampedStart; lineNo <= clampedEnd; lineNo += 1) {
      const list = annotationsByLine.get(lineNo);
      if (list) {
        list.push(ann);
      } else {
        annotationsByLine.set(lineNo, [ann]);
      }
    }

    const endList = annotationsEndingAt.get(clampedEnd);
    if (endList) {
      endList.push(ann);
    } else {
      annotationsEndingAt.set(clampedEnd, [ann]);
    }
  }

  return { annotationsByLine, annotationsEndingAt };
}

export function mapLiveAnnotationsToRemote(annotations: LiveAnnotation[]): RemoteAnnotation[] {
  return annotations.map((ann) => ({
    id: ann.id,
    startLineNumber: ann.line,
    endLineNumber: ann.end_line,
    message: ann.message,
    authorName: ann.author_name ?? "Teacher",
    color: ann.color,
  }));
}

export function computeGridScale(totalSharingCount: number): GridScaleMode {
  if (totalSharingCount <= 0) {
    return "empty";
  }
  if (totalSharingCount === 1) {
    return "single";
  }
  if (totalSharingCount <= 6) {
    return "grid_3x2";
  }
  return "grid_4x3";
}

function isTimestampWithinWindow(
  tsMs: number | undefined,
  nowMs: number,
  windowMs: number,
): boolean {
  if (typeof tsMs !== "number" || !Number.isFinite(tsMs)) {
    return false;
  }
  const age = nowMs - tsMs;
  return age >= 0 && age <= windowMs;
}

export function isStudentRecentlyTyping(
  studentId: number,
  lastTypingAtByStudentId: Readonly<Record<number, number>>,
  nowMs: number,
  windowMs: number = TYPING_ACTIVITY_WINDOW_MS,
): boolean {
  return isTimestampWithinWindow(lastTypingAtByStudentId[studentId], nowMs, windowMs);
}

export function isRosterShareRecentlyTyping(
  student: Pick<LiveRosterShare, "student_id" | "status" | "last_code_at">,
  lastTypingAtByStudentId: Readonly<Record<number, number>>,
  nowMs: number,
  windowMs: number = TYPING_ACTIVITY_WINDOW_MS,
): boolean {
  if (student.status !== "active") {
    return false;
  }
  if (isTimestampWithinWindow(lastTypingAtByStudentId[student.student_id], nowMs, windowMs)) {
    return true;
  }
  if (student.last_code_at) {
    const parsed = Date.parse(student.last_code_at);
    if (isTimestampWithinWindow(parsed, nowMs, windowMs)) {
      return true;
    }
  }
  return false;
}

export function filterAndPaginateRoster(
  roster: readonly LiveRosterShare[],
  options: {
    filter: GridFilterMode;
    page: number;
    pageSize?: number;
    lastTypingAtByStudentId?: Readonly<Record<number, number>>;
    nowMs?: number;
  },
): GridViewResult {
  const nowMs = options.nowMs ?? Date.now();
  const typingMap = options.lastTypingAtByStudentId ?? {};
  const pageSize = Math.min(
    MAX_GRID_SUBSCRIBE_IDS,
    Math.max(1, options.pageSize ?? MAX_GRID_SUBSCRIBE_IDS),
  );

  const sorted = [...roster].sort((a, b) => {
    if (a.hand_raised !== b.hand_raised) {
      return a.hand_raised ? -1 : 1;
    }
    if (a.status !== b.status) {
      return a.status === "active" ? -1 : 1;
    }
    const nameDiff = a.display_name.localeCompare(b.display_name);
    return nameDiff !== 0 ? nameDiff : a.student_id - b.student_id;
  });

  const handRaisedCount = sorted.filter((s) => s.hand_raised).length;
  const notAcCount = sorted.filter((s) => s.latest_verdict !== "AC").length;
  const typingCount = sorted.filter((s) =>
    isRosterShareRecentlyTyping(s, typingMap, nowMs),
  ).length;

  const filtered = sorted.filter((student) => {
    switch (options.filter) {
      case "hand_raised":
        return student.hand_raised;
      case "not_ac":
        return student.latest_verdict !== "AC";
      case "typing":
        return isRosterShareRecentlyTyping(student, typingMap, nowMs);
      case "all":
        return true;
    }
  });

  const scaleMode = computeGridScale(sorted.length);
  const totalPages = Math.max(1, Math.ceil(filtered.length / pageSize));
  const clampedPage = Math.min(totalPages, Math.max(1, Math.floor(options.page || 1)));
  const startIdx = (clampedPage - 1) * pageSize;
  const visibleItems = filtered.slice(startIdx, startIdx + pageSize);

  return {
    scaleMode,
    filtered,
    page: clampedPage,
    totalPages,
    visibleItems,
    visibleStudentIds: visibleItems.map((item) => item.student_id),
    counts: {
      all: sorted.length,
      hand_raised: handRaisedCount,
      not_ac: notAcCount,
      typing: typingCount,
    },
  };
}

function areTakeoverLeasesEqual(
  a: LiveTakeoverLease | null,
  b: LiveTakeoverLease | null,
): boolean {
  if (a === b) {
    return true;
  }
  if (!a || !b) {
    return false;
  }
  return (
    a.student_id === b.student_id &&
    a.teacher_id === b.teacher_id &&
    a.teacher_conn_id === b.teacher_conn_id &&
    a.teacher_name === b.teacher_name &&
    a.revision === b.revision &&
    a.acquired_at === b.acquired_at &&
    a.expires_at === b.expires_at
  );
}

function areCodeSnapshotsEqual(
  a: LiveCodeSnapshot | undefined,
  b: LiveCodeSnapshot | null,
): boolean {
  if (!a && !b) {
    return true;
  }
  if (!a || !b) {
    return false;
  }
  return (
    a.student_id === b.student_id &&
    a.code === b.code &&
    a.language === b.language &&
    a.file_name === b.file_name &&
    a.problem_code === b.problem_code &&
    a.revision === b.revision &&
    a.updated_at === b.updated_at &&
    (a.cursor?.line ?? null) === (b.cursor?.line ?? null) &&
    (a.cursor?.column ?? null) === (b.cursor?.column ?? null)
  );
}

function areAnnotationListsEqual(
  a: readonly LiveAnnotation[] | undefined,
  b: readonly LiveAnnotation[],
): boolean {
  if (!a) {
    return b.length === 0;
  }
  if (a.length !== b.length) {
    return false;
  }
  for (let i = 0; i < a.length; i += 1) {
    const left = a[i];
    const right = b[i];
    if (
      left.id !== right.id ||
      left.line !== right.line ||
      left.end_line !== right.end_line ||
      left.column !== right.column ||
      left.end_column !== right.end_column ||
      left.message !== right.message ||
      left.color !== right.color ||
      left.author_id !== right.author_id ||
      left.author_name !== right.author_name ||
      left.updated_at !== right.updated_at
    ) {
      return false;
    }
  }
  return true;
}

function clearStudentShareState(
  state: LiveSessionClientState,
  extraStudentSelf?: Partial<StudentSelfState>,
  options?: { preservePendingStart?: boolean },
): LiveSessionClientState {
  const pendingKey = options?.preservePendingStart
    ? state.studentSelf.pending_share_file_key
    : null;
  return {
    ...state,
    shareGeneration: state.shareGeneration + 1,
    lastRemoteEditRevision: 0,
    lastTakeoverEdit: null,
    studentSelf: {
      ...state.studentSelf,
      sharing: false,
      share_status: null,
      shared_file_key: pendingKey,
      pending_share_file_key: pendingKey,
      pending_stop_on_reconnect: false,
      pending_stop_via_reclaim: false,
      hand_raised: false,
      under_takeover: false,
      takeover: null,
      annotations: [],
      ...extraStudentSelf,
    },
  };
}

function reduceServerFrame(
  state: LiveSessionClientState,
  frame: LiveServerEnvelope,
  nowMs: number,
): LiveSessionClientState {
  const { type, payload } = frame;
  const nowIso = frame.ts ?? new Date(nowMs).toISOString();

  if (type === "session.state_sync") {
    const sessRec = asRecord(payload.session);
    const sessionMeta: LiveSessionMeta | null = sessRec
      ? {
          id: asNumber(sessRec.id) ?? 0,
          public_id: asString(sessRec.public_id) ?? "",
          org_id: asNumber(sessRec.org_id) ?? 0,
          class_id: asNumber(sessRec.class_id) ?? 0,
          class_name: asString(sessRec.class_name) ?? "",
          title: asString(sessRec.title),
          status: sessRec.status === "ended" ? "ended" : "active",
          started_at: asString(sessRec.started_at) ?? nowIso,
        }
      : state.session;

    const roleInSession: RoleInSession | null =
      payload.role_in_session === "teacher"
        ? "teacher"
        : payload.role_in_session === "student"
          ? "student"
          : state.roleInSession;

    const stage = parseStage(payload.stage);
    const whiteboard = parseWhiteboardState(payload.whiteboard);
    const selfRec = asRecord(payload.self_state);

    if (roleInSession === "student") {
      const myTakeover = parseTakeoverLease(selfRec?.takeover);
      const serverSharing = Boolean(selfRec?.sharing);
      const mustSuppressForPendingStop =
        state.studentSelf.pending_stop_on_reconnect && serverSharing;
      const isSharing = serverSharing && !mustSuppressForPendingStop;
      return {
        ...state,
        connectionStatus: "connected",
        ended: sessionMeta?.status === "ended",
        roleInSession,
        session: sessionMeta,
        stage,
        whiteboard,
        pendingPageCommand: null,
        stateSyncGeneration: state.stateSyncGeneration + 1,
        shareGeneration: isSharing ? state.shareGeneration : state.shareGeneration + 1,
        lastRemoteEditRevision: isSharing ? state.lastRemoteEditRevision : 0,
        lastTakeoverEdit: isSharing ? state.lastTakeoverEdit : null,
        studentSelf: {
          ...state.studentSelf,
          sharing: isSharing,
          share_status: !isSharing
            ? null
            : selfRec?.share_status === "reconnecting"
              ? "reconnecting"
              : selfRec?.share_status === "active"
                ? "active"
                : null,
          shared_file_key: isSharing
            ? (state.studentSelf.shared_file_key ?? state.studentSelf.pending_share_file_key)
            : state.studentSelf.pending_share_file_key,
          pending_stop_on_reconnect: mustSuppressForPendingStop,
          pending_stop_via_reclaim: mustSuppressForPendingStop
            ? (state.studentSelf.pending_stop_via_reclaim || Boolean(selfRec?.under_takeover))
            : false,
          hand_raised: isSharing && Boolean(selfRec?.hand_raised),
          cadence_ms: asPositiveInt(selfRec?.cadence_ms) ?? DEFAULT_SHARE_CADENCE_MS,
          under_takeover: isSharing && Boolean(selfRec?.under_takeover) && myTakeover !== null,
          takeover: isSharing ? myTakeover : null,
          annotations: isSharing ? parseAnnotationsList(selfRec?.annotations) : [],
        },
        lastError: null,
      };
    }

    const nextRoster: Record<number, LiveRosterShare> = {};
    if (Array.isArray(payload.roster_shares)) {
      for (const item of payload.roster_shares) {
        const parsed = parseRosterShare(item);
        if (parsed) {
          nextRoster[parsed.student_id] = parsed;
        }
      }
    }

    const nextCodeByStudentId: Record<number, LiveCodeSnapshot> = {};
    for (const sidStr of Object.keys(state.codeByStudentId)) {
      const sid = Number(sidStr);
      if (nextRoster[sid]) {
        nextCodeByStudentId[sid] = state.codeByStudentId[sid];
      }
    }
    if (stage.student_id !== null && stage.code_snapshot && nextRoster[stage.student_id]) {
      nextCodeByStudentId[stage.student_id] = stage.code_snapshot;
    }

    const nextAnnotationsByStudentId: Record<number, LiveAnnotation[]> = {};
    for (const sidStr of Object.keys(state.annotationsByStudentId)) {
      const sid = Number(sidStr);
      if (nextRoster[sid]) {
        nextAnnotationsByStudentId[sid] = state.annotationsByStudentId[sid];
      }
    }
    if (stage.student_id !== null && nextRoster[stage.student_id]) {
      nextAnnotationsByStudentId[stage.student_id] = stage.annotations;
    }

    const nextTypingByStudentId: Record<number, number> = {};
    for (const sidStr of Object.keys(state.lastTypingAtByStudentId)) {
      const sid = Number(sidStr);
      if (nextRoster[sid]) {
        nextTypingByStudentId[sid] = state.lastTypingAtByStudentId[sid];
      }
    }

    const subscribedIds = Array.isArray(selfRec?.grid_subscribed_ids)
      ? selfRec.grid_subscribed_ids.filter((id): id is number => asPositiveInt(id) !== null)
      : [];

    return {
      ...state,
      connectionStatus: "connected",
      ended: sessionMeta?.status === "ended",
      roleInSession,
      session: sessionMeta,
      stage,
      whiteboard,
      pendingPageCommand: null,
      rosterByStudentId: nextRoster,
      codeByStudentId: nextCodeByStudentId,
      annotationsByStudentId: nextAnnotationsByStudentId,
      lastTypingAtByStudentId: nextTypingByStudentId,
      stateSyncGeneration: state.stateSyncGeneration + 1,
      teacherSelf: {
        conn_id: asString(selfRec?.conn_id),
        focused_student_id: asPositiveInt(selfRec?.focused_student_id),
        grid_subscribed_ids: subscribedIds,
      },
      lastError: null,
    };
  }

  if (type === "session.ended") {
    const endReason = asString(payload.end_reason) ?? "manual";
    return clearStudentShareState({
      ...state,
      ended: true,
      endReason,
      session: state.session ? { ...state.session, status: "ended" } : null,
    });
  }

  if (type === "share.started") {
    const resolvedFileKey =
      state.studentSelf.pending_share_file_key ?? state.studentSelf.shared_file_key;
    return {
      ...state,
      shareGeneration: state.shareGeneration + 1,
      lastRemoteEditRevision: 0,
      lastTakeoverEdit: null,
      studentSelf: {
        ...state.studentSelf,
        sharing: true,
        share_status: "active",
        shared_file_key: resolvedFileKey,
        pending_share_file_key: null,
        pending_stop_on_reconnect: false,
        pending_stop_via_reclaim: false,
        pending_invite: null,
        last_force_stop: null,
      },
    };
  }

  if (type === "share.stopped") {
    return clearStudentShareState(state, undefined, { preservePendingStart: true });
  }

  if (type === "share.set_cadence") {
    const cadence = asPositiveInt(payload.cadence_ms);
    if (cadence === null) {
      return state;
    }
    return {
      ...state,
      studentSelf: {
        ...state.studentSelf,
        cadence_ms: cadence,
      },
    };
  }

  if (type === "share.invite") {
    const teacherId = asPositiveInt(payload.teacher_id) ?? 0;
    const teacherName = asString(payload.teacher_name) || "Teacher";
    return {
      ...state,
      studentSelf: {
        ...state.studentSelf,
        pending_invite: {
          teacher_id: teacherId,
          teacher_name: teacherName,
          message: asString(payload.message),
          received_at: nowIso,
        },
      },
    };
  }

  if (type === "share.force_stopped") {
    return clearStudentShareState(state, {
      last_force_stop: {
        teacher_name: asString(payload.teacher_name) || "Teacher",
        reason: asString(payload.reason) || "teacher_force_stopped",
        received_at: nowIso,
      },
    });
  }

  if (type === "share.roster_updated") {
    const sid = asPositiveInt(payload.student_id);
    if (sid === null) {
      return state;
    }
    const previous = state.rosterByStudentId[sid];
    const parsed = parseRosterShare(payload, previous);
    if (!parsed) {
      return state;
    }
    const typingAdvanced =
      parsed.last_code_at !== null && parsed.last_code_at !== (previous?.last_code_at ?? null);
    return {
      ...state,
      rosterByStudentId: {
        ...state.rosterByStudentId,
        [sid]: parsed,
      },
      lastTypingAtByStudentId: typingAdvanced
        ? { ...state.lastTypingAtByStudentId, [sid]: nowMs }
        : state.lastTypingAtByStudentId,
    };
  }

  if (type === "share.roster_removed") {
    const sid = asPositiveInt(payload.student_id);
    if (sid === null) {
      return state;
    }
    const nextRoster = { ...state.rosterByStudentId };
    delete nextRoster[sid];
    const nextCode = { ...state.codeByStudentId };
    delete nextCode[sid];
    const nextAnns = { ...state.annotationsByStudentId };
    delete nextAnns[sid];
    const nextTyping = { ...state.lastTypingAtByStudentId };
    delete nextTyping[sid];
    return {
      ...state,
      rosterByStudentId: nextRoster,
      codeByStudentId: nextCode,
      annotationsByStudentId: nextAnns,
      lastTypingAtByStudentId: nextTyping,
      teacherSelf:
        state.teacherSelf.focused_student_id === sid
          ? { ...state.teacherSelf, focused_student_id: null }
          : state.teacherSelf,
    };
  }

  if (type === "share.hand_raised") {
    const sid = asPositiveInt(payload.student_id);
    if (sid === null) {
      return state;
    }
    const existing = state.rosterByStudentId[sid];
    if (!existing) {
      return state;
    }
    const raised = Boolean(payload.raised);
    return {
      ...state,
      rosterByStudentId: {
        ...state.rosterByStudentId,
        [sid]: {
          ...existing,
          hand_raised: raised,
          hand_raised_at: raised ? (asString(payload.updated_at) ?? nowIso) : null,
        },
      },
    };
  }

  if (type === "grid.subscribed") {
    const ids = Array.isArray(payload.student_ids)
      ? payload.student_ids.filter((id): id is number => asPositiveInt(id) !== null)
      : [];
    const nextCode = { ...state.codeByStudentId };
    if (Array.isArray(payload.snapshots)) {
      for (const item of payload.snapshots) {
        const snap = parseCodeSnapshot(item);
        if (snap && snap.student_id !== null) {
          nextCode[snap.student_id] = snap;
        }
      }
    }
    return {
      ...state,
      codeByStudentId: nextCode,
      teacherSelf: {
        ...state.teacherSelf,
        grid_subscribed_ids: ids,
      },
    };
  }

  if (type === "code.grid_patch") {
    const snap = parseCodeSnapshot(payload);
    if (!snap || snap.student_id === null) {
      return state;
    }
    const sid = snap.student_id;
    const prevSnap = state.codeByStudentId[sid];
    const codeChanged = prevSnap === undefined || prevSnap.code !== snap.code;
    const existingRoster = state.rosterByStudentId[sid];
    return {
      ...state,
      codeByStudentId: {
        ...state.codeByStudentId,
        [sid]: snap,
      },
      lastTypingAtByStudentId: codeChanged
        ? { ...state.lastTypingAtByStudentId, [sid]: nowMs }
        : state.lastTypingAtByStudentId,
      rosterByStudentId: existingRoster
        ? {
            ...state.rosterByStudentId,
            [sid]: {
              ...existingRoster,
              language: snap.language,
              file_name: snap.file_name,
              problem_code: snap.problem_code,
              revision: snap.revision,
              updated_at: snap.updated_at ?? existingRoster.updated_at,
              last_code_at: codeChanged
                ? (snap.updated_at ?? nowIso)
                : existingRoster.last_code_at,
            },
          }
        : state.rosterByStudentId,
    };
  }

  if (type === "focus.state") {
    const sid = asPositiveInt(payload.student_id);
    if (sid === null) {
      if (state.teacherSelf.focused_student_id === null) {
        return state;
      }
      return {
        ...state,
        teacherSelf: {
          ...state.teacherSelf,
          focused_student_id: null,
        },
      };
    }
    const rawSnap = parseCodeSnapshot(payload.code_snapshot);
    const snap = rawSnap ? { ...rawSnap, student_id: sid } : null;
    const anns = parseAnnotationsList(payload.annotations);
    const takeover = parseTakeoverLease(payload.takeover, sid);
    const existingRoster = state.rosterByStudentId[sid];

    const nextCodeByStudentId =
      snap && !areCodeSnapshotsEqual(state.codeByStudentId[sid], snap)
        ? { ...state.codeByStudentId, [sid]: snap }
        : state.codeByStudentId;
    const nextAnnotationsByStudentId = !areAnnotationListsEqual(
      state.annotationsByStudentId[sid],
      anns,
    )
      ? { ...state.annotationsByStudentId, [sid]: anns }
      : state.annotationsByStudentId;
    const nextRosterByStudentId =
      existingRoster && !areTakeoverLeasesEqual(existingRoster.takeover, takeover)
        ? {
            ...state.rosterByStudentId,
            [sid]: { ...existingRoster, takeover },
          }
        : state.rosterByStudentId;
    const nextTeacherSelf =
      state.teacherSelf.focused_student_id !== sid
        ? { ...state.teacherSelf, focused_student_id: sid }
        : state.teacherSelf;

    if (
      nextCodeByStudentId === state.codeByStudentId &&
      nextAnnotationsByStudentId === state.annotationsByStudentId &&
      nextRosterByStudentId === state.rosterByStudentId &&
      nextTeacherSelf === state.teacherSelf
    ) {
      return state;
    }

    return {
      ...state,
      codeByStudentId: nextCodeByStudentId,
      annotationsByStudentId: nextAnnotationsByStudentId,
      rosterByStudentId: nextRosterByStudentId,
      teacherSelf: nextTeacherSelf,
    };
  }

  if (
    type === "annotation.upserted" ||
    type === "annotation.deleted" ||
    type === "annotation.cleared"
  ) {
    const anns = parseAnnotationsList(payload.annotations);
    if (state.roleInSession === "student") {
      return {
        ...state,
        studentSelf: {
          ...state.studentSelf,
          annotations: anns,
        },
      };
    }
    const sid = asPositiveInt(payload.student_id);
    if (sid === null) {
      return state;
    }
    return {
      ...state,
      annotationsByStudentId: {
        ...state.annotationsByStudentId,
        [sid]: anns,
      },
    };
  }

  if (type === "takeover.acquired") {
    const lease = parseTakeoverLease(payload);
    if (!lease) {
      return state;
    }
    if (state.roleInSession === "student") {
      return {
        ...state,
        studentSelf: {
          ...state.studentSelf,
          under_takeover: true,
          takeover: lease,
        },
      };
    }
    const existing = state.rosterByStudentId[lease.student_id];
    if (!existing) {
      return state;
    }
    return {
      ...state,
      rosterByStudentId: {
        ...state.rosterByStudentId,
        [lease.student_id]: {
          ...existing,
          takeover: lease,
        },
      },
    };
  }

  if (type === "takeover.heartbeat_ack") {
    const sid = asPositiveInt(payload.student_id);
    const expiresAt = asString(payload.expires_at);
    if (sid === null || !expiresAt) {
      return state;
    }
    const existing = state.rosterByStudentId[sid];
    if (!existing?.takeover) {
      return state;
    }
    return {
      ...state,
      rosterByStudentId: {
        ...state.rosterByStudentId,
        [sid]: {
          ...existing,
          takeover: {
            ...existing.takeover,
            expires_at: expiresAt,
          },
        },
      },
    };
  }

  if (type === "takeover.edit") {
    const revision = asNumber(payload.revision) ?? 0;
    if (revision <= state.lastRemoteEditRevision) {
      return state;
    }
    const editEvent: LiveTakeoverEditEvent = {
      student_id: asPositiveInt(payload.student_id) ?? 0,
      teacher_id: asPositiveInt(payload.teacher_id) ?? 0,
      teacher_name: asString(payload.teacher_name) || "Teacher",
      code: asString(payload.code) ?? "",
      language: asString(payload.language) || "cpp20",
      cursor: parseCursor(payload.cursor),
      revision,
      updated_at: asString(payload.updated_at),
    };
    return {
      ...state,
      lastRemoteEditRevision: revision,
      lastTakeoverEdit: editEvent,
      studentSelf: state.studentSelf.takeover
        ? {
            ...state.studentSelf,
            takeover: {
              ...state.studentSelf.takeover,
              revision,
            },
          }
        : state.studentSelf,
    };
  }

  if (type === "takeover.released" || type === "takeover.reclaimed") {
    if (state.roleInSession === "student") {
      if (type === "takeover.reclaimed" && Boolean(payload.stop_sharing)) {
        return clearStudentShareState(state, undefined, { preservePendingStart: true });
      }
      return {
        ...state,
        studentSelf: {
          ...state.studentSelf,
          under_takeover: false,
          takeover: null,
        },
      };
    }
    const sid = asPositiveInt(payload.student_id);
    if (sid === null) {
      return state;
    }
    const existing = state.rosterByStudentId[sid];
    if (!existing) {
      return state;
    }
    return {
      ...state,
      rosterByStudentId: {
        ...state.rosterByStudentId,
        [sid]: {
          ...existing,
          takeover: null,
        },
      },
    };
  }

  if (type === "stage.updated") {
    const nextStage = parseStage(payload);
    if (nextStage.stage_version < state.stage.stage_version) {
      return state;
    }
    return {
      ...state,
      stage: nextStage,
    };
  }

  if (type === "stage.code_update") {
    const incomingVer = asNumber(payload.stage_version) ?? 0;
    if (incomingVer < state.stage.stage_version) {
      return state;
    }
    const nextSnap = parseCodeSnapshot(payload);
    if (!nextSnap) {
      return state;
    }
    return {
      ...state,
      stage: {
        ...state.stage,
        code_snapshot: nextSnap,
        updated_at: nextSnap.updated_at ?? state.stage.updated_at,
      },
    };
  }

  if (type === "stage.annotations_updated") {
    const incomingVer = asNumber(payload.stage_version) ?? 0;
    if (incomingVer < state.stage.stage_version) {
      return state;
    }
    return {
      ...state,
      stage: {
        ...state.stage,
        annotations: parseAnnotationsList(payload.annotations),
      },
    };
  }

  if (type === "stage.custom_run") {
    const incomingVer = asNumber(payload.stage_version) ?? 0;
    if (incomingVer < state.stage.stage_version) {
      return state;
    }
    const run = parseStageCustomRun(payload);
    return {
      ...state,
      stage: {
        ...state.stage,
        custom_run: run,
      },
    };
  }

  if (
    type === "wb.page_created" ||
    type === "wb.page_selected" ||
    type === "wb.page_deleted"
  ) {
    const nextWb = parseWhiteboardState({
      active_page_id: payload.active_page_id ?? state.whiteboard.active_page_id,
      pages: payload.pages ?? state.whiteboard.pages,
      elements:
        type === "wb.page_created"
          ? payload.active_page_id === state.whiteboard.active_page_id
            ? state.whiteboard.elements
            : []
          : (payload.elements ?? state.whiteboard.elements),
      files:
        type === "wb.page_created"
          ? payload.active_page_id === state.whiteboard.active_page_id
            ? state.whiteboard.files
            : {}
          : (payload.files ?? state.whiteboard.files),
      page_version: payload.page_version ?? 0,
      viewport: state.whiteboard.viewport,
    });
    const pending = state.pendingPageCommand;
    const confirmed =
      (type === "wb.page_created" && pending?.kind === "create") ||
      (type === "wb.page_selected" &&
        pending?.kind === "select" && pending.pageId === payload.page_id) ||
      (type === "wb.page_deleted" &&
        pending?.kind === "delete" && pending.pageId === payload.deleted_page_id);
    return {
      ...state,
      pendingPageCommand: confirmed ? null : pending,
      whiteboard: nextWb,
    };
  }

  if (type === "wb.elements_delta") {
    const pageId = asString(payload.page_id);
    if (pageId && pageId !== state.whiteboard.active_page_id) {
      return state;
    }
    const incomingElements = Array.isArray(payload.elements)
      ? payload.elements.filter((el): el is Record<string, unknown> => asRecord(el) !== null)
      : [];
    const byId = new Map<string, Record<string, unknown>>();
    for (const el of state.whiteboard.elements) {
      const id = asString(el.id);
      if (id) {
        byId.set(id, el);
      }
    }
    for (const el of incomingElements) {
      const id = asString(el.id);
      if (!id) continue;
      const current = byId.get(id);
      const version = asNumber(el.version) ?? 0;
      const previousVersion = asNumber(current?.version) ?? -1;
      if (version > previousVersion || (version === previousVersion &&
        (asNumber(el.versionNonce) ?? 0) >= (asNumber(current?.versionNonce) ?? 0))) {
        byId.set(id, el);
      }
    }
    const incomingFiles = asRecord(payload.files) ?? {};
    return {
      ...state,
      whiteboard: {
        ...state.whiteboard,
        elements: Array.from(byId.values()),
        files: Object.keys(incomingFiles).length ? { ...state.whiteboard.files, ...incomingFiles } : state.whiteboard.files,
        page_version: asNumber(payload.page_version) ?? state.whiteboard.page_version,
      },
    };
  }

  if (type === "wb.pointer") {
    const x = asNumber(payload.x);
    const y = asNumber(payload.y);
    if (x === null || y === null || payload.page_id !== state.whiteboard.active_page_id) return state;
    return { ...state, whiteboard: { ...state.whiteboard, pointer: {
      page_id: state.whiteboard.active_page_id, x, y, visible: payload.visible === true,
    } } };
  }

  if (type === "wb.viewport") {
    return {
      ...state,
      whiteboard: {
        ...state.whiteboard,
        viewport: {
          page_id: asString(payload.page_id) ?? state.whiteboard.viewport.page_id,
          scrollX: asNumber(payload.scrollX) ?? state.whiteboard.viewport.scrollX,
          scrollY: asNumber(payload.scrollY) ?? state.whiteboard.viewport.scrollY,
          zoom: asNumber(payload.zoom) ?? state.whiteboard.viewport.zoom,
          updated_at: asString(payload.updated_at),
          teacher_id: asPositiveInt(payload.teacher_id),
        },
      },
    };
  }

  if (type === "error") {
    return {
      ...state,
      lastError: {
        code: asString(payload.code) || "WS_ERROR",
        message: asString(payload.message) || "WebSocket error",
        ref_type: asString(payload.ref_type),
        holder: parseTakeoverLease(payload.holder),
      },
    };
  }

  return state;
}

export function reduceLiveSessionState(
  state: LiveSessionClientState,
  action: LiveSessionAction,
  nowMs: number = Date.now(),
): LiveSessionClientState {
  switch (action.kind) {
    case "ws.connecting":
      return {
        ...state,
        connectionStatus: state.connectionStatus === "reconnecting" ? "reconnecting" : "connecting",
        closeCode: null,
        closeReason: null,
      };
    case "ws.open":
      return {
        ...state,
        connectionStatus: "connected",
        closeCode: null,
        closeReason: null,
      };
    case "ws.reconnecting":
      return {
        ...state,
        connectionStatus: "reconnecting",
        closeCode: action.closeCode ?? state.closeCode,
        closeReason: action.closeReason ?? state.closeReason,
      };
    case "ws.closed": {
      const examBlocked =
        action.closeCode === WS_CLOSE_FORBIDDEN && action.closeReason === "EXAM_MODE_ACTIVE";
      return {
        ...state,
        connectionStatus: "closed",
        closeCode: action.closeCode,
        closeReason: action.closeReason,
        examModeBlocked: state.examModeBlocked || examBlocked,
        ended: state.ended || action.closeCode === WS_CLOSE_NOT_FOUND,
      };
    }
    case "server.frame":
      return reduceServerFrame(state, action.frame, nowMs);
    case "local.wb_page_sent":
      return { ...state, pendingPageCommand: action.command };
    case "local.share_start":
      return {
        ...state,
        shareGeneration: state.shareGeneration + 1,
        lastRemoteEditRevision: 0,
        lastTakeoverEdit: null,
        studentSelf: {
          ...state.studentSelf,
          shared_file_key: action.fileKey,
          pending_share_file_key: action.fileKey,
          pending_stop_on_reconnect: false,
          pending_stop_via_reclaim: false,
          pending_invite: null,
          last_force_stop: null,
        },
      };
    case "local.share_stopped":
      return clearStudentShareState(state, {
        pending_stop_on_reconnect: Boolean(action.pendingStopOnReconnect),
        pending_stop_via_reclaim: Boolean(action.viaTakeoverReclaim),
      });
    case "local.takeover_reclaimed":
      if (action.stopSharing) {
        return clearStudentShareState(state, {
          pending_stop_on_reconnect: Boolean(action.pendingStopOnReconnect),
          pending_stop_via_reclaim: Boolean(action.pendingStopOnReconnect),
        });
      }
      return {
        ...state,
        studentSelf: {
          ...state.studentSelf,
          under_takeover: false,
          takeover: null,
        },
      };
    case "local.dismiss_invite":
      return {
        ...state,
        studentSelf: {
          ...state.studentSelf,
          pending_invite: null,
        },
      };
    case "local.clear_error":
      return {
        ...state,
        lastError: null,
      };
    case "local.set_hand_raised":
      return {
        ...state,
        studentSelf: {
          ...state.studentSelf,
          hand_raised: action.raised,
        },
      };
    case "local.reset":
      return createInitialLiveSessionState();
  }
}

const C_LIKE_KEYWORDS = new Set([
  "if",
  "else",
  "for",
  "while",
  "do",
  "switch",
  "case",
  "break",
  "continue",
  "return",
  "struct",
  "class",
  "public",
  "private",
  "protected",
  "static",
  "const",
  "constexpr",
  "auto",
  "using",
  "namespace",
  "template",
  "typename",
  "new",
  "delete",
  "try",
  "catch",
  "throw",
  "final",
  "import",
  "package",
  "func",
  "range",
  "defer",
  "go",
  "chan",
  "select",
  "type",
  "interface",
  "var",
]);

const PYTHON_KEYWORDS = new Set([
  "def",
  "class",
  "if",
  "elif",
  "else",
  "for",
  "while",
  "in",
  "not",
  "and",
  "or",
  "return",
  "yield",
  "import",
  "from",
  "as",
  "with",
  "try",
  "except",
  "finally",
  "pass",
  "break",
  "continue",
  "lambda",
  "True",
  "False",
  "None",
  "async",
  "await",
]);

const CODE_TYPES = new Set([
  "int",
  "long",
  "short",
  "char",
  "bool",
  "void",
  "float",
  "double",
  "size_t",
  "int64_t",
  "uint64_t",
  "string",
  "vector",
  "map",
  "set",
  "pair",
  "queue",
  "stack",
  "deque",
  "String",
  "List",
  "Map",
  "Set",
  "int64",
  "uint64",
  "byte",
  "rune",
  "error",
  "list",
  "dict",
  "tuple",
  "str",
]);

export function buildPreviewLines(code: string, maxLines: number): string[] {
  const safeMax = Math.max(1, maxLines);
  return code.split(/\r?\n/).slice(0, safeMax);
}

export function tokenizeCodePreviewLine(line: string, language: string): CodeToken[] {
  if (!line) {
    return [{ kind: "plain", text: " " }];
  }
  const isPython = language === "python3" || language === "python";
  const keywords = isPython ? PYTHON_KEYWORDS : C_LIKE_KEYWORDS;
  const trimmed = line.trimStart();

  if (trimmed.startsWith("#include") || trimmed.startsWith("#define") || trimmed.startsWith("#pragma")) {
    return [{ kind: "kw", text: line }];
  }

  const tokens: CodeToken[] = [];
  let i = 0;
  const len = line.length;

  const pushToken = (kind: CodeTokenKind, text: string) => {
    if (!text) {
      return;
    }
    const prev = tokens[tokens.length - 1];
    if (prev && prev.kind === kind) {
      prev.text += text;
    } else {
      tokens.push({ kind, text });
    }
  };

  while (i < len) {
    const ch = line[i];

    if (isPython && ch === "#") {
      pushToken("com", line.slice(i));
      break;
    }
    if (!isPython && ch === "/" && line[i + 1] === "/") {
      pushToken("com", line.slice(i));
      break;
    }
    if (!isPython && ch === "/" && line[i + 1] === "*") {
      const end = line.indexOf("*/", i + 2);
      if (end === -1) {
        pushToken("com", line.slice(i));
        break;
      }
      pushToken("com", line.slice(i, end + 2));
      i = end + 2;
      continue;
    }

    if (ch === '"' || ch === "'") {
      const quote = ch;
      let j = i + 1;
      while (j < len) {
        if (line[j] === "\\" && j + 1 < len) {
          j += 2;
          continue;
        }
        if (line[j] === quote) {
          j += 1;
          break;
        }
        j += 1;
      }
      pushToken("str", line.slice(i, j));
      i = j;
      continue;
    }

    if (/[0-9]/.test(ch)) {
      let j = i + 1;
      while (j < len && /[0-9a-fA-FxX._]/.test(line[j])) {
        j += 1;
      }
      pushToken("num", line.slice(i, j));
      i = j;
      continue;
    }

    if (/[A-Za-z_]/.test(ch)) {
      let j = i + 1;
      while (j < len && /[A-Za-z0-9_]/.test(line[j])) {
        j += 1;
      }
      const word = line.slice(i, j);
      if (keywords.has(word)) {
        pushToken("kw", word);
      } else if (CODE_TYPES.has(word)) {
        pushToken("type", word);
      } else if (line[j] === "(") {
        pushToken("fn", word);
      } else {
        pushToken("plain", word);
      }
      i = j;
      continue;
    }

    pushToken("plain", ch);
    i += 1;
  }

  return tokens.length > 0 ? tokens : [{ kind: "plain", text: " " }];
}
