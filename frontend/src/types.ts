export type Page = 'chat' | 'runs' | 'desktop' | 'memory' | 'evolution' | 'providers' | 'settings'
export type CoreState = 'idle' | 'thinking' | 'awaiting_approval' | 'acting' | 'responding'
export type ConnectionState = 'connecting' | 'online' | 'offline'

export interface Session {
  id: string
  title: string
  created_at: string
  updated_at: string
  message_count?: number
}

export interface ToolCall {
  id: string
  name: string
  arguments: Record<string, unknown>
}

export type AgentPlanStatus = 'pending' | 'approved' | 'rejected' | 'expired' | 'cancelled'

export interface AgentPlanCall extends ToolCall {
  digest: string
  category: string
  description: string
  policy_digest?: string
  approval_required?: boolean
  egress?: MCPEgress
}

export interface AgentPlan {
  id: string
  run_id: string
  session_id: string
  status: AgentPlanStatus
  digest: string
  calls: AgentPlanCall[]
  call_count: number
  summary: string
  review_reasons: string[]
  skill: string | null
  allowed_tools: string[] | null
  created_at: string
  expires_at: string
  expires_in_seconds: number
  decided_at: string | null
}

export type AgentRunState = 'running' | 'awaiting_approval' | 'completed' | 'cancelled' | 'failed'

export interface AgentRunStatus {
  run: {
    id: string
    session_id: string
    status: AgentRunState
    provider: string
    model: string
    error: string | null
    created_at: string
    completed_at: string | null
  }
  active: boolean
  plan: AgentPlan | null
}

export interface AgentRunHistorySummary {
  id: string
  session_id: string
  status: AgentRunState | 'unknown'
  provider: string
  model: string
  created_at: string
  completed_at: string | null
  active: boolean
  journal_entries: number
  error_kind: string | null
}

export interface AgentRunJournalEntry {
  id: number
  kind: string
  title: string
  created_at: string
  data: {
    status?: string
    provider?: string
    model?: string
    call_count?: number
    tool_names?: string[]
    decision?: string
    before_tools?: boolean
    tool?: string
    source?: string
    reason?: string
    error_kind?: string
    authorization_resumed?: boolean
  }
}

export interface AgentRunToolHistory {
  name: string
  started: number
  completed: number
  failed: number
  in_progress: number
  outcome_unknown: number
}

export interface AgentRunHistoryDetail {
  run: AgentRunHistorySummary
  journal: AgentRunJournalEntry[]
  tools: AgentRunToolHistory[]
  journal_available: boolean
  journal_truncated: boolean
  counts_complete: boolean
  invalid_journal_entries: number
  note: string
}

export interface AgentRunHistoryList {
  runs: AgentRunHistorySummary[]
  total: number
  limit: number
  offset: number
  has_more: boolean
  journal_limit: number
  run_journal_limit: number
  note: string
}

export interface Message {
  id: string
  session_id: string
  role: 'system' | 'user' | 'assistant' | 'tool'
  content: string
  tool_calls?: ToolCall[] | null
  tool_call_id?: string | null
  name?: string | null
  metadata: Record<string, any>
  created_at: string
}

export interface Provider {
  id: string
  name: string
  kind: 'demo' | 'openai' | 'openai_compatible' | 'anthropic' | 'gemini' | 'ollama'
  base_url: string
  model: string
  key_hint: string
  has_key: boolean
  allow_private_network: boolean
  local_only: boolean
  enabled: boolean
  active: boolean
  created_at: string
  demo?: boolean
}

export interface ModelCapability {
  id: string
  context_length: number | null
  capabilities: {
    tools: boolean | null
    vision: boolean | null
    streaming: boolean | null
    structured_output: boolean | null
  }
  capability_source: 'endpoint' | 'unknown'
}

export type LocalModelRuntime = 'ollama' | 'lmstudio'

export interface LocalModelInfo extends ModelCapability {
  size_bytes: number | null
  size_vram_bytes: number | null
  modified_at: string | null
  expires_at: string | null
  digest: string | null
  parameter_size: string | null
  quantization_level: string | null
  family: string | null
  running: boolean | null
}

export interface LocalModelInventory {
  runtime: LocalModelRuntime
  scope: 'ollama_installed_and_running' | 'openai_compatible_catalog'
  running_state: 'reported' | 'unavailable' | 'not_reported'
  models: LocalModelInfo[]
  model_count: number
  running_count: number | null
  truncated: boolean
  warnings: string[]
  note: string
}

export interface ProviderRouting {
  order: string[]
  local_only: Record<string, boolean>
  failover_enabled: boolean
  providers: Provider[]
  note: string
}

export interface ProviderUsageSummary {
  providers: Array<{
    provider_id: string
    provider_name: string
    model: string
    configured: boolean
    local_only: boolean
    last_call_local_only: boolean
    calls: number
    successful: number
    errors: number
    input_tokens: number
    output_tokens: number
    total_tokens: number
    average_latency_ms: number
    fallback_attempts: number
    fallback_successes: number
    last_used_at: string
    models: string[]
    error_kinds: string[]
  }>
  event_limit: number
  limit_reached: boolean
  cost: 'not_inferred'
  note: string
}

export interface MemoryItem {
  id: string
  content: string
  tags: string[]
  source: string
  trust: string
  trust_reason: string
  suppressed: boolean
  reviewed_at?: string | null
  recallable: boolean
  review_required: boolean
  created_at: string
  updated_at: string
  last_used_at?: string | null
  reinforcement: number
  feedback_count: number
  feedback_signal: '' | 'helpful' | 'not_helpful'
  last_feedback_at?: string | null
  score?: number
  hop?: number
  root_id?: string
  relation?: string | null
  graph_weight?: number | null
}

export interface MemoryCurationProposal {
  id: string
  kind: 'link' | 'deduplicate' | 'forget' | 'conflict'
  status: 'pending' | 'applied' | 'rejected'
  reason: string
  weight: number
  revision: string
  current_revision: string
  stale: boolean
  created_at: string
  reviewed_at: string | null
  targets: Array<{
    id: string
    content: string
    source: string
    trust: string
    reinforcement: number
    feedback_signal: '' | 'helpful' | 'not_helpful'
  }>
}

export interface MemorySuppression {
  content_hash: string
  content: string
  source: string
  created_at: string
}

export interface KnowledgeDocument {
  id: string
  filename: string
  chunks: number
  trusted_chunks: number
  quarantined_chunks: number
  review_required: boolean
  created_at: string
  revision: string
}

export interface KnowledgeDocumentDetail extends KnowledgeDocument {
  items: Array<{ id: string; content: string; trust: string }>
}

export interface MemoryGraph {
  nodes: Array<{ id: string; label: string; group: string; trust: string; created_at: string }>
  links: Array<{ source: string; target: string; relation: string; weight: number }>
}

export interface Proposal {
  id: string
  lineage_id: string
  name: string
  description: string
  instructions: string
  allowed_tools: string[]
  status: 'pending' | 'active' | 'rejected' | 'archived' | 'superseded'
  source: 'agent' | 'manual'
  version: number
  supersedes_id: string | null
  superseded_by_id: string | null
  created_at: string
  reviewed_at: string | null
}

export type MCPTransportName = 'streamable_http' | 'stdio'

export interface MCPEgress {
  server_id: string
  server_name: string
  server_revision: number
  tool_revision: number
  transport: MCPTransportName
  destination: string
  data: string
  response: string
}

export interface MCPToolPolicy {
  remote_name: string
  public_name: string
  title: string
  description: string
  input_schema: Record<string, any>
  output_schema: Record<string, any> | null
  annotations: Record<string, any>
  annotations_untrusted: true
  definition_digest: string
  enabled: boolean
  revision: number
  discovered_revision: number
  last_seen_at: string
}

export interface MCPServer {
  id: string
  name: string
  transport: MCPTransportName
  destination: string
  allow_private_network: boolean
  enabled: boolean
  revision: number
  connection_state: 'disconnected' | 'connecting' | 'connected'
  last_error_kind: string
  has_saved_token: boolean
  credential_hint: string
  created_at: string
  updated_at: string
  last_connected_at: string | null
  tools: MCPToolPolicy[]
}

export interface MCPServerList {
  servers: MCPServer[]
  policy: string
  supported_protocol_versions: string[]
}

export interface MCPServerCreate {
  name: string
  transport: MCPTransportName
  url?: string
  command?: string
  args?: string[]
  token?: string
  allow_private_network: boolean
  confirmation?: string
}

export interface MCPServerUpdate {
  expected_revision: number
  confirmation: string
  name?: string
  transport?: MCPTransportName
  url?: string
  command?: string
  args?: string[]
  token?: string
  allow_private_network?: boolean
  clear_token?: boolean
}

export interface MCPAuditEvent {
  id: number
  server_id: string
  server_name: string
  event: string
  tool_name: string
  remote_name: string
  run_id: string | null
  session_id: string | null
  destination: string
  revision: number
  outcome: string
  created_at: string
}

export interface MCPAuditList {
  events: MCPAuditEvent[]
  total: number
  limit: number
  offset: number
  note: string
}

export interface Capability {
  name: string
  description: string
  parameters: Record<string, any>
  dynamic: boolean
  category: string
  status: 'built-in' | 'skill' | 'mcp'
  source?: string
  approval_required?: boolean
  server_id?: string
  remote_name?: string
  policy_digest?: string
  egress?: MCPEgress
}

export interface Settings {
  active_provider: string
  assistant_name: string
  user_name: string
  persona: string
  timezone: string
  auto_memory: boolean
  memory_curation: boolean
  memory_retrieval: boolean
  self_evolution: boolean
  proactive_suggestions: boolean
  voice_replies: boolean
  voice_push_to_talk: boolean
  voice_input_language: string
  voice_reply_voice: string
  voice_reply_rate: number
  voice_reply_pitch: number
  provider_failover: boolean
  tool_approval_mode: 'automatic' | 'plan_first'
  tool_approval_required: string[]
  session_retention_days: number
  memory_retention_days: number
}

export interface RuntimeConfigurationCheck {
  id: string
  label: string
  status: 'ready' | 'attention' | 'info'
  detail: string
}

export interface RuntimeConfiguration {
  listener: { host: string; port: number; loopback: boolean }
  frontend: { development_port: number; preview_port: number }
  storage: {
    data_dir: string
    database_path: string
    workspace_dir: string
    schema_version: number
  }
  security: {
    api_token_configured: boolean
    master_key_source: 'environment' | 'local_file' | 'missing'
    allowed_hosts: string[]
    cors_origins: string[]
    api_docs_enabled: boolean
  }
  runtime: {
    native_shell: boolean
    timezone: string
    active_provider: string
    provider_failover: boolean
    configured_provider_count: number
  }
  checks: RuntimeConfigurationCheck[]
  note: string
}

export interface ActivityEvent {
  id: number
  run_id: string | null
  session_id: string | null
  type: string
  title: string
  detail: string
  created_at: string
}

export interface Stats {
  memory: {
    memories: number
    suppressions: number
    connections: number
    latest: string | null
    trusted: number
    pending: number
    quarantined: number
    unknown: number
    recall_policy: string
  }
  proposals: { pending: number; active: number; rejected: number; archived: number; superseded?: number }
  capabilities: number
  sessions: number
  runs: Record<string, number>
  active_provider: string
}

export interface DesktopFeature {
  id: string
  name: string
  category: string
  description: string
  source: 'openultron' | 'ultron' | 'shared'
  status: 'ready' | 'partial' | 'planned'
  risk: 'low' | 'medium' | 'high' | 'privacy'
  runtime: 'core' | 'python' | 'tauri' | 'integration'
  enabled: boolean
  available: boolean
  controllable: boolean
  native_shell_required: boolean
  approval_required: boolean
  dependency?: string
  notes?: string
}

export interface PilotWindow {
  handle: string
  title: string
}

export interface PilotWindowList {
  mode: 'read-only-exact-window'
  windows: PilotWindow[]
  window_count: number
  truncated: boolean
  read_error_count: number
  warnings: string[]
  note: string
}

export interface PilotElement {
  id: number
  name: string
  type: string
  sensitive: boolean
}

export interface PilotSnapshot {
  snapshot_id: string
  mode: 'read-only-uia-metadata'
  window: PilotWindow
  elements: PilotElement[]
  element_count: number
  text_included: boolean
  text: string[]
  visited_count: number
  redaction_count: number
  read_error_count: number
  truncated: boolean
  text_truncated: boolean
  warnings: string[]
  expires_in_seconds: number
  note: string
}

export interface PilotPlanAction {
  index: number
  command: 'click' | 'type' | 'press' | 'wait' | 'done'
  target: string
  risk: 'standard' | 'confirmation' | 'blocked'
  blocked: boolean
  confirmation_required: boolean
  detail: string
}

export interface PilotPlan {
  snapshot_id: string
  valid: boolean
  review_state: 'invalid' | 'blocked' | 'confirmation_required' | 'reviewed_dry_run'
  execution: 'approval_required' | 'not_available'
  plan_digest: string
  actions: PilotPlanAction[]
  errors: string[]
  blocked_count: number
  confirmation_required: boolean
  note: string
}

export type PilotExecutionMode = 'strict' | 'autonomous'
export type PilotExecutionState = 'awaiting_approval' | 'running' | 'completed' | 'cancelled' | 'failed'

export interface PilotExecutionStatus {
  execution_id: string
  mode: PilotExecutionMode
  status: PilotExecutionState
  plan_digest: string
  action_count: number
  completed_actions: number
  next_action_index: number | null
  current: { action: PilotPlanAction; action_digest: string } | null
  input_executed: boolean
  input_attempted: boolean
  global_input_hooks_installed: boolean
  generation: number
  note: string
}

export interface PilotActionLogItem {
  id: number
  execution_id: string
  plan_digest: string
  mode: PilotExecutionMode
  action_index: number
  command: PilotPlanAction['command']
  target: string
  risk: PilotPlanAction['risk']
  status: string
  window_handle: string
  window_title: string
  detail: string
  created_at: string
  completed_at: string | null
}

export interface PilotActionLog {
  items: PilotActionLogItem[]
  total: number
  limit: number
  offset: number
  next_offset: number | null
  truncated: boolean
  note: string
}

export interface PilotStatus {
  state: 'partial'
  native_shell: boolean
  native_available: boolean
  inspection_enabled: boolean
  active: boolean
  input_execution: 'guarded_windows_only' | 'unavailable'
  snapshot_count: number
  generation: number
  execution: PilotExecutionStatus | null
  execution_retiring: boolean
  emergency_stop: {
    stopped: boolean
    reason: string
    double_escape_window_seconds: number
    movement_threshold_pixels: number
    idle_timeout_seconds: number
    global_input_hooks_installed: boolean
    global_input_hooks_failed: boolean
    explicit_stop: 'available'
    double_escape: string
    physical_mouse: string
  }
  note: string
}

export interface DesktopStatus {
  platform: string
  native_shell: boolean
  python_version: string
  features: DesktopFeature[]
  counts: { ready: number; partial: number; planned: number; enabled: number; total: number }
  voice: Record<string, any>
  pilot: PilotStatus
}

export type ReminderRecurrenceType = 'none' | 'interval' | 'daily' | 'weekly'
export type ReminderRecurrenceUnit = 'minutes' | 'hours' | 'days' | 'weeks'

export interface ReminderRecurrenceInput {
  type: ReminderRecurrenceType
  interval: number
  unit: ReminderRecurrenceUnit
  timezone: string
}

export interface Reminder {
  id: string
  title: string
  kind: 'reminder' | 'timer'
  due_at: string
  created_at: string
  status: 'scheduled' | 'due' | 'delivered' | 'cancelled'
  recurrence_type: ReminderRecurrenceType
  recurrence_interval: number
  recurrence_unit: ReminderRecurrenceUnit
  recurrence_timezone: string
  revision: number
  last_acknowledged_at: string | null
}

export interface NetworkInventory {
  captured_at: string
  mode: 'read-only-local'
  active_checks: false
  interfaces: Array<{
    name: string
    is_up: boolean
    mtu: number
    speed_mbps: number
    addresses: Array<{ family: string; address: string }>
  }>
  listeners: Array<{
    protocol: 'TCP' | 'UDP'
    state: 'listening' | 'bound'
    address: string
    port: number
    scope: string
    exposure: string
    pid: number | null
    process: string
  }>
  connections: Array<{
    protocol: 'TCP' | 'UDP'
    local: { address: string; port: number | null }
    remote: { address: string; port: number; scope: string }
    pid: number | null
    process: string
  }>
  connections_included: boolean
  io_counters: {
    bytes_sent: number
    bytes_received: number
    packets_sent: number
    packets_received: number
    errors_in: number
    errors_out: number
  } | null
  error: string
  note: string
}

export interface GitInspection {
  captured_at: string
  branch: string | null
  detached: boolean
  has_commits: boolean
  head: string | null
  branches: string[]
  branches_truncated: boolean
  status: Array<{ code: string; path: string }>
  status_total: number
  status_truncated: boolean
  diff: Array<{ additions: number | null; deletions: number | null; binary: boolean; path: string }>
  diff_total: number
  diff_truncated: boolean
  diff_check: 'clean' | 'issues_found' | 'unavailable'
  commits: Array<{ id: string; short_id: string; subject: string }>
  filters_disabled: number
  text_limit: number
  read_only: true
  note: string
}

export interface NativeRuntimeStatus {
  ready: boolean
  port: number
  pid: number | null
  mode: 'development' | 'packaged'
  shortcutReady: boolean
  trayReady: boolean
}

export interface WSEvent {
  type: string
  [key: string]: any
}
