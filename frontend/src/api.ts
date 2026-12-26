import type {
  ActivityEvent,
  AgentPlan,
  AgentPlanStatus,
  AgentRunStatus,
  AgentRunHistoryDetail,
  AgentRunHistoryList,
  Capability,
  DesktopStatus,
  GitInspection,
  KnowledgeDocument,
  KnowledgeDocumentDetail,
  LocalModelInventory,
  LocalModelRuntime,
  MemoryCurationProposal,
  MemoryGraph,
  MemoryItem,
  MemorySuppression,
  Message,
  MCPAuditList,
  MCPServer,
  MCPServerCreate,
  MCPServerList,
  MCPServerUpdate,
  ModelCapability,
  NetworkInventory,
  PilotActionLog,
  PilotExecutionMode,
  PilotExecutionStatus,
  PilotPlan,
  PilotSnapshot,
  PilotWindowList,
  Proposal,
  Provider,
  ProviderRouting,
  ProviderUsageSummary,
  Reminder,
  ReminderRecurrenceInput,
  RuntimeConfiguration,
  Session,
  Settings,
  Stats,
} from './types'
import { isNativeShell, nativeInvoke } from './native'

const TOKEN_KEY = 'ultron-one-api-token'
let sessionToken = ''
let apiBase = ''
let nativePreparation: Promise<void> | null = null

interface NativeRuntimeConfig {
  apiBase: string
  apiToken: string
  port: number
  mode: 'development' | 'packaged'
}

export const getApiToken = () => sessionToken || localStorage.getItem(TOKEN_KEY) || ''
export const setApiToken = (token: string) => {
  sessionToken = ''
  if (token) localStorage.setItem(TOKEN_KEY, token)
  else localStorage.removeItem(TOKEN_KEY)
}

/** Resolve the loopback sidecar once per webview. Browser previews stay same-origin. */
export function prepareApi(): Promise<void> {
  if (!isNativeShell()) return Promise.resolve()
  if (!nativePreparation) {
    nativePreparation = (async () => {
      const config = await nativeInvoke<NativeRuntimeConfig>('runtime_config')
      const url = new URL(config.apiBase)
      const port = Number(url.port || 80)
      if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || port !== config.port) {
        throw new Error('The native runtime returned an invalid loopback address.')
      }
      apiBase = config.apiBase.replace(/\/$/, '')
      // Deliberately memory-only: a per-launch credential is not persisted.
      sessionToken = config.apiToken
    })().catch((error) => {
      nativePreparation = null
      throw error
    })
  }
  return nativePreparation
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number) {
    super(message)
    this.name = 'ApiError'
  }
}

async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  await prepareApi()
  const token = getApiToken()
  const headers = new Headers(options.headers)
  if (options.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  if (token) headers.set('Authorization', `Bearer ${token}`)
  const response = await fetch(`${apiBase}/api${path}`, { ...options, headers })
  if (!response.ok) {
    let detail = `Request failed (${response.status})`
    try {
      const body = await response.json()
      detail = body.detail || body.error || detail
    } catch {
      // Keep the status-based message when a proxy returns non-JSON.
    }
    throw new ApiError(typeof detail === 'string' ? detail : JSON.stringify(detail), response.status)
  }
  if (response.status === 204) return undefined as T
  return response.json() as Promise<T>
}

const json = (method: string, body?: unknown): RequestInit => ({
  method,
  body: body === undefined ? undefined : JSON.stringify(body),
})

export const api = {
  health: () => request<{ status: string; version: string }>('/health'),
  runtimeConfiguration: () => request<RuntimeConfiguration>('/runtime-configuration'),
  sessions: () => request<{ sessions: Session[] }>('/sessions'),
  createSession: (title?: string) => request<{ session: Session }>('/sessions', json('POST', { title })),
  deleteSession: (id: string) => request<{ deleted: boolean }>(`/sessions/${id}`, json('DELETE')),
  messages: (sessionId: string) => request<{ session: Session; messages: Message[] }>(`/sessions/${sessionId}/messages`),
  chat: (sessionId: string, content: string, providerId?: string, waitForCompletion = true) => request<any>('/chat', json('POST', {
    session_id: sessionId,
    content,
    provider_id: providerId,
    wait_for_completion: waitForCompletion,
  })),
  agentRun: (runId: string) => request<AgentRunStatus>(`/agent/runs/${encodeURIComponent(runId)}`),
  agentRuns: (limit = 50, offset = 0) => request<AgentRunHistoryList>(`/agent/runs?${new URLSearchParams({ limit: String(limit), offset: String(offset) }).toString()}`),
  agentRunHistory: (runId: string) => request<AgentRunHistoryDetail>(`/agent/runs/${encodeURIComponent(runId)}/history`),
  cancelAgentRun: (runId: string) => request<{ run_id: string; cancelled: boolean }>(`/agent/runs/${encodeURIComponent(runId)}/cancel`, json('POST')),
  agentPlans: (sessionId?: string, status: AgentPlanStatus = 'pending') => {
    const query = new URLSearchParams({ status })
    if (sessionId) query.set('session_id', sessionId)
    return request<{ plans: AgentPlan[]; storage: 'process_local_expiring'; note: string }>(`/agent/plans?${query.toString()}`)
  },
  reviewAgentPlan: (planId: string, planDigest: string, approve: boolean) => request<{ plan: AgentPlan }>(`/agent/plans/${encodeURIComponent(planId)}/review`, json('POST', { plan_digest: planDigest, approve })),
  providers: () => request<{ providers: Provider[]; active_id: string }>('/providers'),
  createProvider: (payload: unknown) => request<{ provider: Provider }>('/providers', json('POST', payload)),
  updateProvider: (id: string, payload: unknown) => request<{ provider: Provider }>(`/providers/${id}`, json('PUT', payload)),
  activateProvider: (id: string) => request<{ providers: Provider[]; active_id: string }>(`/providers/${id}/activate`, json('POST')),
  deleteProvider: (id: string) => request<{ deleted: boolean; id: string; provider_telemetry_removed: number }>(`/providers/${id}`, json('DELETE')),
  testProvider: (id: string) => request<any>(`/providers/${id}/test`, json('POST')),
  testProviderPayload: (payload: unknown) => request<any>('/providers/test', json('POST', payload)),
  discoverModels: (payload: unknown) => request<{ models: string[]; model_details: ModelCapability[]; truncated: boolean }>('/providers/models', json('POST', payload)),
  inspectLocalModels: (payload: { runtime: LocalModelRuntime; base_url: string; api_key: string | null; allow_private_network: boolean }) => request<LocalModelInventory>('/providers/local-models', json('POST', payload)),
  providerRouting: () => request<ProviderRouting>('/providers/routing'),
  updateProviderRouting: (order: string[] | null, localOnly: Record<string, boolean> | null) => request<ProviderRouting>('/providers/routing', json('PUT', { order, local_only: localOnly })),
  resetProviderRouting: (confirmation: string) => request<ProviderRouting>('/providers/routing/reset', json('POST', { confirmation })),
  providerUsage: () => request<ProviderUsageSummary>('/providers/usage'),
  clearProviderUsage: (confirmation: string) => request<{ removed: number; scope: string }>('/providers/usage/clear', json('POST', { confirmation })),
  memories: (query = '') => request<{ memories: MemoryItem[]; stats: Stats['memory'] }>(`/memories${query ? `?query=${encodeURIComponent(query)}` : ''}`),
  knowledgeDocuments: () => request<{ documents: KnowledgeDocument[] }>('/knowledge/documents'),
  knowledgeDocument: (id: string) => request<{ document: KnowledgeDocumentDetail }>(`/knowledge/documents/${id}`),
  ingestKnowledgeDocument: (filename: string, text: string | null, contentBase64: string | null = null) => request<{ document: KnowledgeDocument }>('/knowledge/documents', json('POST', { filename, text, content_base64: contentBase64 })),
  deleteKnowledgeDocument: (id: string) => request<{ deleted: boolean; chunks: number }>(`/knowledge/documents/${id}`, json('DELETE')),
  createMemory: (content: string, tags: string[]) => request<{ memory: MemoryItem }>('/memories', json('POST', { content, tags })),
  updateMemory: (id: string, expectedContent: string, content: string, tags: string[]) => request<{ memory: MemoryItem; note: string }>(`/memories/${id}`, json('PATCH', { expected_content: expectedContent, content, tags })),
  suppressMemory: (id: string, content: string) => request<{ memory: MemoryItem; note: string }>(`/memories/${id}/do-not-remember`, json('POST', { expected_content: content })),
  memorySuppressions: () => request<{ suppressions: MemorySuppression[]; policy: string; note: string }>('/memory/suppressions'),
  allowMemorySuppression: (contentHash: string, content: string) => request<{ allowed: MemorySuppression; note: string }>(`/memory/suppressions/${contentHash}/allow`, json('POST', { expected_content: content })),
  reviewMemory: (id: string, content: string, trust: 'trusted' | 'untrusted', confirmation: string) => request<{ memory: MemoryItem }>(`/memories/${id}/review`, json('POST', { expected_content: content, trust, confirmation })),
  feedbackMemory: (id: string, content: string, signal: 'helpful' | 'not_helpful') => request<{ memory: MemoryItem; proposal: MemoryCurationProposal | null; changed: boolean }>(`/memories/${id}/feedback`, json('POST', { expected_content: content, signal })),
  memoryCuration: () => request<{ proposals: MemoryCurationProposal[]; pending: number; policy: string }>('/memory/curation'),
  organizeMemory: () => request<{ proposals: MemoryCurationProposal[]; created: number; applied: number }>('/memory/curation/organize', json('POST')),
  reviewMemoryCuration: (id: string, approve: boolean, revision: string, confirmation: string) => request<{ proposal: MemoryCurationProposal }>(`/memory/curation/${id}/review`, json('POST', { approve, expected_revision: revision, confirmation })),
  deleteMemory: (id: string) => request<{ deleted: boolean }>(`/memories/${id}`, json('DELETE')),
  reviewKnowledgeDocument: (id: string, filename: string, chunks: number, revision: string, confirmation: string) => request<{ reviewed: boolean; chunks: number }>(`/knowledge/documents/${id}/review`, json('POST', { filename, chunks, revision, confirmation })),
  memoryGraph: () => request<MemoryGraph>('/memory/graph'),
  proposals: () => request<{ proposals: Proposal[]; counts: Stats['proposals']; capabilities: Capability[] }>('/proposals'),
  createProposal: (payload: unknown) => request<{ proposal: Proposal }>('/proposals', json('POST', payload)),
  reviseProposal: (id: string, payload: unknown) => request<{ proposal: Proposal }>(`/proposals/${encodeURIComponent(id)}/revisions`, json('POST', payload)),
  reviewProposal: (id: string, approve: boolean, expectedVersion?: number) => request<{ proposal: Proposal }>(`/proposals/${encodeURIComponent(id)}/review`, json('POST', { approve, ...(expectedVersion === undefined ? {} : { expected_version: expectedVersion }) })),
  archiveProposal: (id: string, expectedVersion?: number) => request<{ proposal: Proposal }>(`/proposals/${encodeURIComponent(id)}/archive`, json('POST', expectedVersion === undefined ? {} : { expected_version: expectedVersion })),
  capabilities: () => request<{ capabilities: Capability[] }>('/capabilities'),
  mcpServers: () => request<MCPServerList>('/mcp/servers'),
  createMCPServer: (payload: MCPServerCreate) => request<{ server: MCPServer }>('/mcp/servers', json('POST', payload)),
  updateMCPServer: (id: string, payload: MCPServerUpdate) => request<{ server: MCPServer }>(`/mcp/servers/${encodeURIComponent(id)}`, json('PUT', payload)),
  setMCPServerEnabled: (id: string, enabled: boolean, expectedRevision: number, confirmation: string) => request<{ server: MCPServer }>(`/mcp/servers/${encodeURIComponent(id)}/enable`, json('POST', { enabled, expected_revision: expectedRevision, confirmation })),
  connectMCPServer: (id: string, expectedRevision: number, confirmation: string) => request<{ server: MCPServer }>(`/mcp/servers/${encodeURIComponent(id)}/connect`, json('POST', { expected_revision: expectedRevision, confirmation })),
  setMCPToolPolicy: (id: string, remoteName: string, enabled: boolean, expectedRevision: number, expectedToolRevision: number, confirmation: string) => request<{ server: MCPServer }>(`/mcp/servers/${encodeURIComponent(id)}/tools`, json('POST', {
    remote_name: remoteName,
    enabled,
    expected_revision: expectedRevision,
    expected_tool_revision: expectedToolRevision,
    confirmation,
  })),
  deleteMCPServer: (id: string, expectedRevision: number, confirmation: string) => request<{ deleted: boolean; id: string }>(`/mcp/servers/${encodeURIComponent(id)}`, json('DELETE', { expected_revision: expectedRevision, confirmation })),
  mcpAudit: (serverId: string, limit = 50, offset = 0) => request<MCPAuditList>(`/mcp/audit?${new URLSearchParams({ server_id: serverId, limit: String(limit), offset: String(offset) }).toString()}`),
  events: () => request<{ events: ActivityEvent[] }>('/events'),
  stats: () => request<Stats>('/stats'),
  settings: () => request<{ settings: Settings }>('/settings'),
  updateSettings: (values: Partial<Settings>) => request<{ settings: Settings }>('/settings', json('PATCH', values)),
  desktopStatus: () => request<DesktopStatus>('/desktop/status'),
  setDesktopFeature: (featureId: string, enabled: boolean, confirmation?: string) => request<{ feature: any }>('/desktop/features', json('PATCH', { feature_id: featureId, enabled, ...(confirmation !== undefined ? { confirmation } : {}) })),
  desktopSystem: (includeProcesses = false) => request<any>(`/desktop/system${includeProcesses ? '?include_processes=true' : ''}`),
  networkInventory: (includeConnections = false) => request<NetworkInventory>(`/desktop/network-inventory${includeConnections ? '?include_connections=true' : ''}`),
  gitInspection: () => request<GitInspection>('/desktop/git-inspection'),
  pilotWindows: () => request<PilotWindowList>('/desktop/pilot/windows', json('POST', {})),
  inspectPilotWindow: (handle: string, title: string, includeText: boolean) => request<PilotSnapshot>('/desktop/pilot/inspect', json('POST', { handle, title, include_text: includeText })),
  reviewPilotPlan: (snapshotId: string, plan: string) => request<PilotPlan>('/desktop/pilot/plan', json('POST', { snapshot_id: snapshotId, plan })),
  executePilot: (snapshotId: string, plan: string, planDigest: string, mode: PilotExecutionMode, confirmation?: string) => request<PilotExecutionStatus>('/desktop/pilot/execute', json('POST', {
    snapshot_id: snapshotId,
    plan,
    plan_digest: planDigest,
    mode,
    ...(confirmation !== undefined ? { confirmation } : {}),
  })),
  approvePilotAction: (executionId: string, actionIndex: number, actionDigest: string) => request<PilotExecutionStatus>('/desktop/pilot/approve', json('POST', {
    execution_id: executionId,
    action_index: actionIndex,
    action_digest: actionDigest,
  })),
  pilotActions: (limit = 50, offset = 0, executionId?: string) => {
    const query = new URLSearchParams({ limit: String(limit), offset: String(offset) })
    if (executionId) query.set('execution_id', executionId)
    return request<PilotActionLog>(`/desktop/pilot/actions?${query.toString()}`)
  },
  stopPilot: () => request<{ stopped: boolean; active: false; input_executed: boolean; input_attempted: boolean; generation: number; note: string }>('/desktop/pilot/stop', json('POST', {})),
  openApp: (alias: string) => request<any>('/desktop/open-app', json('POST', { alias })),
  weather: (location: string) => request<any>('/desktop/weather', json('POST', { location })),
  reminders: () => request<{ reminders: Reminder[] }>('/desktop/reminders'),
  dueReminders: () => request<{ reminders: Reminder[]; delivery: string }>('/desktop/reminders/due'),
  createReminder: (title: string, dueAt: string, recurrence?: ReminderRecurrenceInput) => request<{ reminder: Reminder }>('/desktop/reminders', json('POST', { title, due_at: dueAt, kind: 'reminder', ...(recurrence ? { recurrence } : {}) })),
  editReminder: (id: string, title: string, dueAt: string, recurrence?: ReminderRecurrenceInput) => request<{ reminder: Reminder }>(`/desktop/reminders/${id}`, json('PATCH', { title, due_at: dueAt, ...(recurrence ? { recurrence } : {}) })),
  snoozeReminder: (id: string, minutes: number) => request<{ reminder: Reminder }>(`/desktop/reminders/${id}/snooze`, json('POST', { minutes })),
  acknowledgeReminder: (id: string) => request<{ reminder: Reminder }>(`/desktop/reminders/${id}/delivered`, json('POST')),
  createTimer: (seconds: number, label: string) => request<{ reminder: Reminder }>('/desktop/timers', json('POST', { seconds, label })),
  cancelReminder: (id: string) => request<{ cancelled: boolean; id: string; reminder?: Reminder }>(`/desktop/reminders/${id}`, json('DELETE')),
  export: () => request<Record<string, unknown>>('/export'),
  importData: (data: unknown) => request<any>('/import', json('POST', data)),
  clearData: (scope: string, confirmation: string) => request<any>('/data/clear', json('POST', { scope, confirmation })),
}

export const webSocketUrl = () => {
  if (apiBase) {
    const url = new URL(apiBase)
    url.protocol = 'ws:'
    url.pathname = '/ws'
    url.search = ''
    url.hash = ''
    return url.toString()
  }
  const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
  return `${protocol}//${window.location.host}/ws`
}
