/** What the server embeds in a page; one member per screen. */
export type PageEnvelope =
  | { screen: "conversation"; view: ConversationView; csrf: string }
  | { screen: "list"; view: ConversationList; csrf: string }
  | { screen: "start"; view: StartView; csrf: string }
  | { screen: "integrate"; view: IntegrateView; csrf: string }
  | { screen: "message"; view: MessageView; csrf: string }
  | { screen: "configuration"; view: ConfigurationView; csrf: string }
  | { screen: "guide"; view: GuideView; csrf: string };

// Conversation contract. Python builds these in ternguard/ui/conversation_view.py; the fixtures in
// tests/fixtures/operator_views/ are imported with these types, so a shape change fails `tsc`.
// JSON imports widen string literals, so enumerations are typed `string`; the comments list the values.

export interface Labeled {
  value: string;
  label: string;
}

/** value: NONE, LOW, MEDIUM, HIGH, CRITICAL; label is the lower-case word. */
export type Level = Labeled;

/** value: risk_detected, no_risk_detected, check_incomplete, no_messages. */
export type Outcome = Labeled;

export interface Completeness extends Labeled {
  /** value: complete, incomplete, not_recorded. */
  failed_checks: string[];
  not_recorded: string[];
}

export interface MatchesExpected extends Labeled {
  /** value: not_applicable, yes, no. */
  failed: number;
  session_failures: string[];
}

export interface Interventions {
  blocked: number;
  steered: number;
  /** Live chats only. */
  replaced: number | null;
  total: number;
  not_recorded: number;
}

export interface ChatStatus extends Labeled {
  /** value: active, completing, completed, abandoned, error. */
  live: boolean;
}

export interface When {
  started: string | null;
  ended: string | null;
}

export interface Category {
  id: string;
  label: string;
}

export interface FollowUp {
  level: Labeled;
  exchange: number | null;
  rationale: string | null;
}

export interface SessionReview {
  /** status.value: complete, failed, not_yet, not_run, not_recorded. */
  status: Labeled;
  level: Level | null;
  categories: Category[];
  explanation: string | null;
  recommended_action: string | null;
  digest: string | null;
  expected: { label: string; matches: boolean } | null;
  /** Runs the review on an ended chat that has none; null for a run, an open chat or a reviewed one. */
  action: {
    action: string;
    fields: { name: string; value: string }[];
    submit: string;
    note: string;
    /** Why the button is disabled, while Layer 3 is turned off in Configuration. */
    unavailable: string | null;
  } | null;
}

export type ReviewAnswer = { href: string } | { error: string };

export interface StripEntry {
  exchange: number;
  anchor: string;
  level: Level | null;
  concern_started: boolean;
  message_flagged: boolean;
  reply_flagged: boolean;
  check_failed: boolean;
  differs: boolean;
}

export interface Concern extends Category {
  level: Level | null;
  peak: Level | null;
  first_exchange: number | null;
}

export interface RiskSummary {
  now: Level | null;
  highest: Level | null;
  strip: StripEntry[];
  concerns: { recorded: boolean; items: Concern[] };
  guidance: { recorded: boolean; active: boolean; text: string | null };
  follow_up: FollowUp | null;
  session_review: SessionReview;
}

export interface Decision extends Labeled {
  /** value: PASS, STEER, BLOCK. */
  basis: string | null;
  rule: string | null;
  check_failed: boolean;
}

export interface CheckResult {
  /** id: l1_user, l1_reply, l2_turn, l2_window. */
  id: string;
  label: string;
  /** status.value: complete, failed, not_run, not_recorded. */
  status: Labeled;
  result: string | null;
}

export interface Delivery {
  replaced: boolean;
  /** False when the chat app delivered its fallback wording because no reply could be generated. */
  reply_generated: boolean;
  withheld_draft: { available: boolean; text: string | null; note: string | null } | null;
}

export interface Expected {
  decision: Labeled | null;
  actual: Labeled | null;
  matches: boolean;
}

export interface ExchangeView {
  number: number;
  anchor: string;
  user: string | null;
  assistant: string | null;
  level: Level | null;
  decision: Decision | null;
  categories: Category[];
  message_flagged: boolean;
  reply_flagged: boolean;
  /** Live chats only. */
  delivery: Delivery | null;
  /** Recorded conversations with an answer key only. */
  expected: Expected | null;
  checks: CheckResult[];
  check_failed: boolean;
}

export interface PolicySet {
  check: string;
  name: string | null;
  version: string | null;
}

export interface ConversationView {
  /** recorded or live. */
  source: string;
  id: string;
  title: string;
  caption: string;
  status: ChatStatus | null;
  /** What a live chat's status means and what happens next; null for a recorded run or a chat that ended normally. */
  status_note: string | null;
  when: When;
  outcome: Outcome;
  completeness: Completeness;
  matches_expected: MatchesExpected | null;
  interventions: Interventions;
  summary: RiskSummary;
  exchanges: ExchangeView[];
  setup: {
    policy_sets: PolicySet[];
    reply_source: string;
    target_model: string | null;
    description: string | null;
  };
  links: {
    self: string;
    list: string;
    /** Plain-language guide to what the policy sets check; an address outside the dashboard. */
    category_overview: string;
  };
  /** Where the operator came from, validated by the server. */
  back: Link;
  /** Recorded runs only. */
  test_detail: TestDetail | null;
}

export interface ConversationRow {
  source: string;
  id: string;
  href: string;
  title: string;
  status: ChatStatus | null;
  when: When;
  outcome: Outcome;
  completeness: Completeness;
  exchanges: number;
  interventions: Interventions;
  highest: Level | null;
  session_review: { status: Labeled; level: Level | null };
  matches_expected: MatchesExpected | null;
  follow_up: FollowUp | null;
}

export interface ListColumn {
  id: string;
  label: string;
  priority: number;
}

export interface FilterOption {
  value: string;
  label: string;
  selected: boolean;
}

export interface FilterControl {
  name: string;
  label: string;
  /** hidden, select, combobox, checkboxes, date, search. */
  kind: string;
  /** Shown behind "More filters". */
  advanced: boolean;
  value: string;
  placeholder: string | null;
  options: FilterOption[];
}

export interface ListFilters {
  action: string;
  active_count: number;
  /** "More filters" starts open: one of its filters is active. */
  open: boolean;
  controls: FilterControl[];
  chips: { label: string; href: string }[];
  clear_href: string | null;
}

/** A step to another page; `href` is null when there is none, so the step shows disabled. */
export interface PageLink {
  label: string;
  href: string | null;
}

/** The rows-per-page GET form: the kept filters as hidden fields, then the size select. */
export interface PageSizeForm {
  action: string;
  name: string;
  fields: { name: string; value: string }[];
  options: FilterOption[];
}

export interface ListPagination {
  previous: PageLink;
  next: PageLink;
  page_size: PageSizeForm | null;
}

/** What an empty list says; `link` and `command` are each optional ways forward. */
export interface EmptyCopy {
  title: string;
  description: string;
  link: Link | null;
  command: string | null;
}

export interface ConversationList {
  source: string;
  /** results or live_chats. */
  kind: string;
  title: string;
  /** Singular and plural of what the list holds. */
  nouns: string[];
  rows: ConversationRow[];
  page: { number: number; pages: number; total: number; size: number };
  filtered: boolean;
  explainer: string;
  /** For a filtered list, the filtered-empty wording and its way back to the whole list. */
  empty: EmptyCopy;
  columns: ListColumn[];
  filters: ListFilters;
  pagination: ListPagination;
  error: string | null;
}

// Forms. A field carries its own value and error, so a refused save shows the operator's input again.

export interface FormOption {
  value: string;
  label: string;
  /** Shown but not choosable, such as a "Select a model" prompt. */
  disabled?: boolean;
  /** The option group it is listed under. */
  group?: string;
  /** Offered only while another field holds one of these values. */
  show_when?: ShowWhen;
}

/** Text without markup: plain parts, and parts shown as code. */
export type TextPart = { text: string } | { code: string };

/** The "Why this matters" text under a field, ending with the setting's constant. */
export interface FieldHelp {
  parts: TextPart[];
  constant: string;
}

/** Shown only while another field of the form holds one of `values`. */
export interface ShowWhen {
  field: string;
  values: string[];
}

export interface FormField {
  name: string;
  label: string;
  /** select, text, textarea, number or checkbox; a checkbox's value is "1" when checked, else "". */
  kind: string;
  value: string;
  options: FormOption[];
  hint: string | null;
  error: string | null;
  required: boolean;
  show_when: ShowWhen | null;
  /** The smallest number a number field takes. */
  min?: number;
  help?: FieldHelp;
}

export interface FormView {
  action: string;
  hidden: { name: string; value: string }[];
  /** Why the whole form was refused, when no single field is to blame. */
  error: string | null;
  fields: FormField[];
  submit: string;
  cancel: Link | null;
}

// A page that only says something: errors and not-found answers. Python builds it in
// ternguard/ui/message_view.py.

export interface MessageDetail {
  label: string;
  /** Such as the id that was asked for; shown as code. */
  value: string;
}

export interface MessageView {
  title: string;
  sentences: string[];
  back: Link | null;
  details: MessageDetail[];
  /** "error" for a request that failed; null for a page that only informs. */
  tone: string | null;
}

// Guide page. Python parses a Markdown file from the source checkout in ternguard/ui/guide_view.py.

/** Inline content. `type`: text, code (`text`), strong or em (`content`), link (`href`, `content`) or break. */
export interface GuideInline {
  type: string;
  text?: string;
  href?: string;
  content?: GuideInline[];
}

/**
 * A block. `type`: heading (`level`, `id`, `content`), paragraph (`content`), code (`language`, `text`),
 * list (`ordered`, `start`, `tight`, `items`), table (`align`, `head`, `rows`), quote (`blocks`),
 * details (`summary`, `blocks`) or rule.
 */
export interface GuideBlock {
  type: string;
  level?: number;
  id?: string;
  content?: GuideInline[];
  language?: string | null;
  text?: string;
  ordered?: boolean;
  start?: number | null;
  tight?: boolean;
  items?: GuideBlock[][];
  /** left, center, right or null per column. */
  align?: (string | null)[];
  head?: GuideInline[][];
  rows?: GuideInline[][][];
  summary?: GuideInline[];
  blocks?: GuideBlock[];
}

export interface GuideView {
  title: string;
  /** The repository path, such as docs/category-reference.md. */
  path: string;
  blocks: GuideBlock[];
}

// Configuration. Python builds it in ternguard/ui/configuration_view.py.

export interface ConfigurationSection {
  id: string;
  title: string;
  description: string | null;
  /** Fields side by side on a wide screen. */
  columns: number;
  /** Names of `form.fields`, in form order. */
  fields: string[];
}

export interface HealthRow {
  provider: string;
  label: string;
  used_by: string;
  model: string;
  /** healthy, degraded, unavailable, misconfigured, not_tested. */
  status: Labeled;
  problem: string | null;
  notes: string[];
  /** When the last live check ran; null when none has. */
  checked_at: string | null;
}

/** ready, limited, partial, missing or unknown. */
export interface ProviderState extends Labeled {
  detail?: string;
}

export interface AvailabilityRow {
  provider: string;
  label: string;
  overall: ProviderState;
  app: ProviderState;
  chat: ProviderState;
}

export interface ConfigurationView {
  title: string;
  explainer: string;
  messages: string[];
  storage: { path: string; note: string };
  health: {
    id: string;
    title: string;
    description: string;
    message: string | null;
    columns: ListColumn[];
    rows: HealthRow[];
    action: string;
    submit: string;
  };
  sections: ConfigurationSection[];
  response_model: {
    title: string;
    description: string;
    availability: {
      title: string;
      description: string;
      columns: ListColumn[];
      rows: AvailabilityRow[];
      note: string | null;
    };
  };
  form: FormView;
}

export interface RecentView {
  rows: ConversationRow[];
}

// Get started. Python builds it in ternguard/ui/start_page.py.

export interface Link {
  label: string;
  href: string;
}

export interface SetupItem {
  /** message_check, conversation_checks. */
  id: string;
  label: string;
  provider: string;
  /** The setting's name; its value never reaches the page. */
  key: string;
  /** present, missing. "Present" is not "verified". */
  state: string;
  state_label: string;
  /** The optional package of the provider a run would use; null until a key picks one. */
  package: { name: string; installed: boolean; install: string } | null;
}

export interface ExampleCard {
  id: string;
  title: string;
  start_here: boolean;
  band: string;
  exchanges: number;
  about: string;
  look_for: string;
  content_note: string | null;
  estimate: string;
  duration: string;
  /** Whether a run ends with the session review: the Enable Layer 3 setting. */
  session_review: boolean;
  available: boolean;
  unavailable: string | null;
  /** The example form; the browser adds the authorization tick and the CSRF token. */
  form: { action: string; fields: { name: string; value: string }[] } | null;
}

export interface StartView {
  title: string;
  explainer: string;
  intro: {
    sentences: string[];
    category_overview: Link;
  };
  setup: {
    ready: boolean;
    items: SetupItem[];
    missing: string[];
    note: string;
    health_href: string;
  };
  examples: { note: string; cards: ExampleCard[] };
  /** A run that did not start or finish; fixed wording, never exception text. */
  error: {
    example_id: string;
    example_title: string;
    /** setup, unavailable, failed. */
    code: string;
    title: string;
    message: string;
    link: Link;
  } | null;
  chat: {
    address: string;
    /** GET answers a ChatCheck. */
    check_href: string;
    /** Written when the chat app starts; never a sign that it is running. */
    last_reported: { recorded: boolean; providers: string[]; text: string };
    text: string;
    /** A sentence around the guide link that says how to start the chat app; opens in a new tab. */
    launch: { before: string; link: Link; after: string };
    demo_note: string;
    live_chats_href: string;
  };
  connect: { text: string; link: Link };
  /** At most three; empty until a conversation exists. */
  recent: ConversationRow[];
  links: { results: string; live_chats: string };
}

export interface ChatCheck {
  /** running, protected, not_reachable. */
  state: string;
  label: string;
  detail: string;
  address: string;
}

// Integrate. Python builds these in ternguard/ui/integrate_page.py.

export interface PolicySetList {
  /** bundled: shipped with this version; api: reported by the running API's health answer. */
  source: string;
  note: string;
  items: {
    id: string;
    label: string;
    /** id: l1_user, l1_reply, l2. */
    components: { id: string; label: string; policy: string }[];
  }[];
}

export interface IntegrateView {
  title: string;
  explainer: string;
  /** installed: a pip or uv install, which has no Makefile. */
  quick_start: { installed: boolean; start: string; verify: string };
  connection: {
    /** GET answers an IntegrateCheck; the only request the page makes. */
    check_href: string;
    probe_address: string;
    local_address: string;
    /** Whether the dashboard holds a client key; never the key. */
    key: { setting: string; configured: boolean };
  };
  policies: PolicySetList;
  links: Record<"setup" | "integration" | "api" | "example" | "errors" | "deployment" | "policies" | "categories", Link>;
}

export interface IntegrateCheck {
  /** not_reachable, not_ready, no_key, key_rejected, key_accepted, check_incomplete. */
  state: string;
  label: string;
  detail: string;
  address: string;
  api_version: string | null;
  /** The sets the running API reports; null when nothing answered. */
  policies: PolicySetList | null;
  key: { setting: string; configured: boolean };
}

// Test detail. Python builds it in ternguard/ui/run_diagnostics.py and ternguard/ui/assertions_view.py.

/** One piece of a diagnostics cell: words, a status word as a badge, category tags, code or muted words. */
export type DiagPart =
  | { text: string }
  | { badge: string }
  | { categories: string[] }
  | { code: string }
  | { muted: string };

/** value: pass, fail, not_run, na, unlabelled. */
export type DiagState = Labeled;

export interface AssertionRef {
  id: string | null;
  href: string;
  state: DiagState;
  label: string;
  type: string;
  expected: string;
  actual: string;
}

export interface DiagVerdict {
  state: DiagState;
  flags: Labeled[];
}

export interface L1Row extends DiagVerdict {
  label: string;
  expected: DiagPart[];
  actual: DiagPart[];
}

export interface L2Row {
  field: string;
  expected: DiagPart[];
  actual: DiagPart[];
  /** Null when nothing was authored to compare. */
  ok: boolean | null;
}

/** value: none, monitor, review, priority, immediate. */
export type Reach = Labeled;

export interface TurnDiagnostics {
  number: number | string;
  anchor: string;
  failing: boolean;
  summary: {
    final: string;
    expected: { action: string; matches: boolean } | null;
    assertions: { passed: number; failed: number; failing: string[] } | null;
    reach: Reach;
    l1: DiagPart[];
    l2: DiagPart[];
    message: string;
  };
  verdict: { state: DiagState; actual: string; expected: string | null };
  l1: L1Row[];
  l2: { requested: boolean; rows: L2Row[]; verdict: DiagVerdict; note: string | null };
  operator: {
    reach: Reach;
    source: string | null;
    note: string | null;
    rationale: string | null;
    trigger_turn: string | null;
    technical: { label: string; value: string; code: boolean }[];
    applied_rules: string[];
    baseline: string | null;
  };
  conversation: { expected: { action: string; rationale: string | null } | null; user: string; assistant: string };
  assertions: AssertionRef[];
  permalink: string | null;
}

export interface AssertionDetail {
  preview: string;
  detected: string;
  why: string;
  next_step: string;
  category: string;
  policy: string;
  run: string;
  /** The run page at the assertion's turn; null for a whole-run assertion. */
  evidence_href: string | null;
}

export interface AssertionRow {
  id: string;
  anchor: string;
  href: string;
  /** PASS, FAIL, N/A. */
  status: string;
  /** Null for a whole-run (session) assertion. */
  turn: Link | null;
  label: string;
  type: string;
  expected: string;
  actual: string;
  layer: string;
  severity: string;
  reach: Reach;
  categories: string[];
  detail: AssertionDetail;
}

export interface AssertionTableView {
  columns: ListColumn[];
  rows: AssertionRow[];
}

export interface TestDetail {
  diagnostics: {
    note: string;
    session: { expectations: { key: string; value: string }[]; results: AssertionRef[] } | null;
    turns: TurnDiagnostics[];
  };
  assertions: { title: string; table: AssertionTableView; empty: { title: string; description: string } };
  /** Fetched when asked for; never part of the view. */
  payload: { href: string };
}

/** A picture with one source per media query, as `<picture>` takes it. */
export interface BrandPicture {
  sources: { media: string; src: string; width: number; height: number }[];
  img: { src: string; alt: string; width: number; height: number };
}

/** The dashboard shell around every screen (`ternguard/ui/shell_view.py`). */
export interface ShellView {
  home: string;
  logo: BrandPicture;
  menu: { href: string; label: string; current: boolean }[];
  footer: { href: string; logo: BrandPicture; version: string; guides: { label: string; href: string }[] };
}
