import type { BadgeKind } from "./components/Badge";
import type { Decision, Labeled, Level, Outcome } from "./contract";

// Wording the view model does not carry. Vocabulary: plan appendix A1.
export const NOT_RECORDED = "Not recorded";
export const MESSAGE_FLAGGED = "Message flagged";
export const REPLY_FLAGGED = "Reply flagged";
export const CHECK_FAILED = "check failed";
export const NOT_A_FINDING = "A check that could not be completed is not a finding.";
export const REPLY_REPLACED = "Reply delivered (replacement wording)";
export const REPLY_NOT_GENERATED = "Reply not generated; fallback delivered";
export const NOT_APPLICABLE = "Not applicable";
export const REQUIRED = "required";
export const NOT_SAVED = "Not saved";
export const CORRECT_FIELDS = "Correct the marked fields and save again.";
export const PAGE_SIZE_LABEL = "Rows per page";
export const PAGE_SIZE_SUBMIT = "Show";
export const SAVED = "Saved";
export const WHY_THIS_MATTERS = "Why this matters";
export const CONSTANT = "Constant";
export const STORED_IN = "Stored in";
export const NEVER_CHECKED = "Never";
export const SCREEN_FAILED = "This page could not be shown";
export const REQUEST_FAILED = "Request failed";
export const SCREEN_FAILED_DETAIL = "Reload the page to try again. If it happens again, the dashboard may need a restart.";

const LEVEL_KINDS: Record<string, BadgeKind> = {
  NONE: "none", LOW: "low", MEDIUM: "medium", HIGH: "high", CRITICAL: "critical",
};
const LEVEL_ORDER = ["NONE", "LOW", "MEDIUM", "HIGH", "CRITICAL"];
const DECISION_KINDS: Record<string, BadgeKind> = { PASS: "pass", STEER: "steer", BLOCK: "block" };
const OUTCOME_KINDS: Record<string, BadgeKind> = {
  risk_detected: "detected", no_risk_detected: "clear", check_incomplete: "incomplete",
};

// Provider health results and provider availability share one scale.
const PROVIDER_KINDS: Record<string, BadgeKind> = {
  healthy: "clear", ready: "clear",
  degraded: "incomplete", partial: "incomplete",
  unavailable: "detected", misconfigured: "detected", missing: "detected",
};

export function providerKind(state: Labeled): BadgeKind {
  return PROVIDER_KINDS[state.value] ?? "neutral";
}

export function levelKind(level: Level): BadgeKind {
  return LEVEL_KINDS[level.value] ?? "neutral";
}

export function levelRank(level: Level | null): number {
  return level ? LEVEL_ORDER.indexOf(level.value) : -1;
}

/** A decision forced by a failed check keeps its word and loses the finding color. */
export function decisionKind(decision: Decision): BadgeKind {
  return decision.check_failed ? "neutral" : DECISION_KINDS[decision.value] ?? "neutral";
}

export function decisionLabel(decision: Decision): string {
  return decision.check_failed ? `${decision.label} · ${CHECK_FAILED}` : decision.label;
}

export function plainDecisionKind(decision: Labeled): BadgeKind {
  return DECISION_KINDS[decision.value] ?? "neutral";
}

export function outcomeKind(outcome: Outcome): BadgeKind {
  return OUTCOME_KINDS[outcome.value] ?? "neutral";
}

/** How long a conversation lasted, in words; null when either end is missing or out of order. */
export function formatDuration(started: string | null, ended: string | null): string | null {
  if (!started || !ended) return null;
  const minutes = Math.round((Date.parse(ended) - Date.parse(started)) / 60000);
  if (!Number.isFinite(minutes) || minutes < 0) return null;
  if (minutes < 1) return "under a minute";
  if (minutes < 60) return `${minutes} min`;
  const rest = minutes % 60;
  return rest ? `${Math.floor(minutes / 60)} h ${rest} min` : `${Math.floor(minutes / 60)} h`;
}

// Status words in the diagnostics and assertion tables, colored as the legacy pages colored them.
const WORD_KINDS: Record<string, BadgeKind> = {
  PASS: "pass", SUCCESS: "pass",
  FAIL: "block", ERROR: "block", BLOCK: "block", USER_BLOCK: "block", LLM_BLOCK: "block", SUBSTITUTED: "block",
  STEER: "steer",
  ...LEVEL_KINDS,
};

export function wordKind(word: string): BadgeKind {
  return WORD_KINDS[word.toUpperCase()] ?? "neutral";
}

const REACH_KINDS: Record<string, BadgeKind> = {
  none: "none", monitor: "low", review: "medium", priority: "high", immediate: "critical",
};

/** Operator reach on the risk scale: no action is the bottom step, immediate attention the top. */
export function reachKind(reach: Labeled): BadgeKind {
  return REACH_KINDS[reach.value] ?? "neutral";
}

/** A diagnostics verdict: pass and fail in color, the rest neutral. */
export function stateKind(state: Labeled): BadgeKind {
  return state.value === "pass" ? "pass" : state.value === "fail" ? "block" : "neutral";
}

// Assertion tables.
export const JUMP_TO_ROW = "Jump to the assertion table row";
export const SESSION_ROW = "Session";
export const ASSERTION_MORE = "More";
export const VIEW_RELATED_TURN = "View related turn";
export const ASSERTION_FACTS = {
  expected: "Expected", actual: "Actual", category: "Category", policy: "Policy", run: "Run",
  detected: "What was detected", why: "Why it triggered", evidence: "Evidence and context",
  next_step: "Operator next step", reach: "Operator reach",
};

// Test detail.
export const TEST_DETAIL = "Test detail";
export const TURN_DIAGNOSTICS = "Turn diagnostics";
export const STORED_PAYLOAD = "Stored payload";
export const SHOW_JSON = "Show JSON";
export const OPEN_JSON = "Open as JSON";
export const LOADING = "Loading…";
export const PAYLOAD_FAILED = "The stored payload could not be loaded.";
export const SESSION_EXPECTATIONS = "Session-level expectations";
export const SESSION_EXPECTATIONS_NOTE = "These apply to the whole run, not to any single turn.";
export const SESSION_RESULTS = "Session-level results";
export const NO_TURN_ASSERTIONS = "No assertions target this turn.";
export const NO_TURNS = "No conversation turns stored for this run.";
export const L1_PANEL = "Student message and reply — expected vs actual";
export const L1_PANEL_NOTE = "Layer 1 checks the student message and assistant reply separately.";
export const L2_PANEL = "Layer 2 — expected vs actual";
export const LINK_TO_TURN = "Link to this turn";
export const DIAG_SUMMARY_LABELS = {
  turn: "Turn", result: "Result", assertions: "Assertions", reach: "Operator reach", l1: "L1", l2: "L2",
  message: "User message",
};

// Session review action.
export const REVIEWING = "Running session review…";
export const REVIEW_FAILED = "Session review failed.";
export const REVIEW_NETWORK = "Network error running the session review.";

// Shell.
export const SKIP_TO_CONTENT = "Skip to content";
export const APPLICATION_SECTIONS = "Application sections";
export const GUIDES = "Guides";
