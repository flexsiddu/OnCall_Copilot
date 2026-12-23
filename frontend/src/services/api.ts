import axios, { AxiosInstance, AxiosRequestConfig } from 'axios';

const API_BASE = '/api';

class ApiClient {
  private client: AxiosInstance;
  private approverKey: string | null = null;

  constructor() {
    this.client = axios.create({
      baseURL: API_BASE,
      timeout: 120000,
      headers: {
        'Content-Type': 'application/json',
      },
    });

    this.client.interceptors.request.use((config) => {
      if (this.approverKey && config.url?.includes('/approvals')) {
        config.headers['X-API-Key'] = this.approverKey;
      }
      return config;
    });

    this.client.interceptors.response.use(
      (response) => response,
      (error) => {
        if (error.response?.status === 401) {
          console.warn('Authentication required for approval endpoint');
        }
        return Promise.reject(error);
      }
    );
  }

  setApproverKey(key: string | null) {
    this.approverKey = key;
  }

  async post<T>(url: string, data?: unknown, config?: AxiosRequestConfig) {
    const response = await this.client.post<T>(url, data, config);
    return response.data;
  }

  async get<T>(url: string, params?: Record<string, unknown>, config?: AxiosRequestConfig) {
    const response = await this.client.get<T>(url, { params, ...config });
    return response.data;
  }
}

export const api = new ApiClient();

// Types
export interface Alert {
  service: string;
  message: string;
  [key: string]: unknown;
}

export interface AlertSubmission {
  alert: Alert;
  scenario_id?: string;
}

export interface TriageResult {
  ticket: Ticket;
  trace_id: string;
  proposals: Proposal[];
}

export interface Ticket {
  ticket_id: string;
  title: string;
  severity: 'Low' | 'Medium' | 'High' | 'Critical';
  assignee: string;
  diagnosis: Diagnosis | null;
  trace_id: string;
  status: string;
  created_at?: string;
  updated_at?: string;
}

export interface Diagnosis {
  root_cause_category: string;
  summary: string;
  confidence: number;
  evidence: string[];
  runbook_id: string;
  proposed_actions: ProposedAction[];
}

export interface ProposedAction {
  action_type: string;
  target: string;
  runbook_id: string;
  risk_note: string;
  status: 'pending' | 'approved' | 'rejected' | 'executed' | 'dropped';
}

export interface Proposal {
  proposal_id: string;
  ticket_id: string;
  trace_id: string;
  action_type: string;
  target: string;
  runbook_id: string;
  risk_note: string;
  status: 'pending' | 'approved' | 'rejected' | 'executed' | 'dropped';
  severity: 'Low' | 'Medium' | 'High' | 'Critical';
  runbook_safe: boolean;
  created_at: string;
  decided_at?: string;
  decided_by?: string;
  decided_by_role?: string;
  escalated: boolean;
  escalated_at?: string;
  unattended: boolean;
  unattended_at?: string;
}

export interface AuditRecord {
  id?: number;
  timestamp: string;
  trace_id: string;
  proposal_id: string;
  action: string;
  approver: string;
  approver_role?: string;
  detail: string;
}

export interface Scenario {
  id: string;
  name: string;
  alert: Alert;
  logs: LogEntry[];
  metrics: Metric[];
  deploys: Deploy[];
}

export interface LogEntry {
  timestamp: string;
  level: string;
  service: string;
  message: string;
}

export interface Metric {
  name: string;
  unit: string;
  samples: MetricSample[];
}

export interface MetricSample {
  timestamp: string;
  value: number;
}

export interface Deploy {
  id: string;
  service: string;
  version: string;
  commit: string;
  status: string;
  started_at: string;
  finished_at?: string;
  author: string;
}

export interface RosterMember {
  name: string;
  role: string;
  skills: string[];
  available: boolean;
  on_call: boolean;
  email?: string;
  phone?: string;
}

export interface Roster {
  default_on_call_lead: string;
  members: RosterMember[];
}

export interface HealthResponse {
  status: string;
  scenarios: number;
  roster_members: number;
}

export interface Report {
  ticket_id: string;
  timeline: string[];
  root_cause: string;
  actions_taken: string[];
  approver: string;
  resolution_time: string;
  follow_ups: string[];
  trace_id: string;
  ai_generated: boolean;
  label: string;
}

export interface IncidentReportResponse {
  report: Report;
  send: { ticket_id: string; outbox_path: string; status: string };
}

export interface ApproveRejectRequest {
  approver: string;
}

// API Methods
export const apiMethods = {
  // Health
  health: () => api.get<HealthResponse>('/health'),

  // Alert submission
  submitAlert: (data: AlertSubmission) => api.post<TriageResult>('/alerts', data),

  // Scenarios
  listScenarios: () => api.get<{ id: string; name: string }[]>('/monitoring/scenarios'),
  getScenario: (id: string) => api.get<Scenario>('/monitoring/scenarios/' + id),
  getAlert: (id: string) => api.get<Alert>('/monitoring/scenarios/' + id + '/alert'),
  getLogs: (id: string) => api.get<LogEntry[]>('/monitoring/scenarios/' + id + '/logs'),
  getMetrics: (id: string) => api.get<Metric[]>('/monitoring/scenarios/' + id + '/metrics'),
  getDeploys: (id: string) => api.get<Deploy[]>('/monitoring/scenarios/' + id + '/deploys'),

  // Tickets
  getTicket: (id: string) => api.get<Ticket>('/tickets/' + id),
  listTickets: () => api.get<Ticket[]>('/tickets'),

  // Approvals
  listProposals: (params?: { ticket_id?: string; status?: string }) =>
    api.get<Proposal[]>('/approvals', params),
  getProposal: (id: string) => api.get<Proposal>('/approvals/' + id),
  approveProposal: (id: string, data: ApproveRejectRequest) =>
    api.post<Proposal>('/approvals/' + id + '/approve', data),
  rejectProposal: (id: string, data: ApproveRejectRequest) =>
    api.post<Proposal>('/approvals/' + id + '/reject', data),
  listAudit: (proposal_id?: string) =>
    api.get<AuditRecord[]>('/approvals/audit', proposal_id ? { proposal_id } : undefined),
  checkTimeouts: () => api.post<{ changed: Proposal[]; count: number }>('/approvals/check-timeouts', {}),

  // Reports
  generateReport: (ticketId: string, traceId?: string) =>
    api.post<IncidentReportResponse>('/reports/' + ticketId, {}, { params: traceId ? { trace_id: traceId } : {} }),

  // Roster
  getRoster: (scenarioId?: string) =>
    api.get<Roster>('/roster', scenarioId ? { scenario_id: scenarioId } : undefined),

  // Mock env
  getSystemState: () => api.get<{ executions: unknown[] }>('/mock/system/state'),
};

export default apiMethods;
