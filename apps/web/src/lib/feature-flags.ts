export interface PlatformFeatureFlags {
  aiTestcaseGenerator: boolean;
  aiBilingualTranslation: boolean;
  importApiTokens: boolean;
  problemGovernance: boolean;
  orgLifecycleExports: boolean;
  systemAlertingOps: boolean;
  assignmentsAndContests: boolean;
  teachingBoardLive: boolean;
  communityAndTemplates: boolean;
}

export const PLATFORM_FEATURE_FLAGS: Readonly<PlatformFeatureFlags> = Object.freeze({
  aiTestcaseGenerator: false,
  aiBilingualTranslation: false,
  importApiTokens: false,
  problemGovernance: false,
  orgLifecycleExports: false,
  systemAlertingOps: false,
  assignmentsAndContests: false,
  teachingBoardLive: false,
  communityAndTemplates: false,
});

export function isFeatureEnabled(flag: keyof PlatformFeatureFlags): boolean {
  return PLATFORM_FEATURE_FLAGS[flag];
}
