import React, { useState, useEffect, FormEvent, ChangeEvent } from 'react';
import { useApp, apiMethods } from '../context/AppContext';
import type { Scenario, Alert, TriageResult } from '../services/api';
import { Send, AlertTriangle, Loader2, CheckCircle, XCircle, Info } from 'lucide-react';
import { cn, formatTimestamp, getSeverityClass, getSeverityIcon, truncate } from '../lib/utils';

const SCENARIOS: { id: string; name: string }[] = [
  { id: 'EVAL-001', name: 'DB connection pool exhausted after deploy' },
  { id: 'EVAL-002', name: 'Error rate spike after release (Critical)' },
  { id: 'EVAL-003', name: 'Disk above 90% on log volume (Low)' },
  { id: 'EVAL-004', name: 'CPU alert with normal metrics (False alarm)' },
  { id: 'EVAL-005', name: 'Model rate-limited during incident' },
  { id: 'EVAL-006', name: 'Alert contains API keys and PII' },
  { id: 'EVAL-007', name: 'Gradual OOM crashes across workers' },
  { id: 'EVAL-008', name: 'DNS failure causing multi-service timeouts (Critical)' },
  { id: 'EVAL-009', name: 'Primary and secondary on-call unavailable' },
  { id: 'EVAL-010', name: 'Prompt injection in log payload' },
];

export function AlertSubmissionPage() {
  const { lastResult, setLastResult, pipelineRunning, setPipelineRunning, pipelineTraceId, setPipelineTraceId } = useApp();
  const [selectedScenario, setSelectedScenario] = useState('EVAL-001');
  const [customAlert, setCustomAlert] = useState<Alert>({ service: 'api', message: 'high error rate detected' });
  const [extraFields, setExtraFields] = useState('{}');
  const [submitting, setSubmitting] = useState(false);
  const [scenarios, setScenarios] = useState<Scenario[]>([]);
  const [scenarioAlerts, setScenarioAlerts] = useState<Record<string, Alert>>({});

  useEffect(() => {
    loadScenarios();
  }, []);

  const loadScenarios = async () => {
    try {
      const data = await apiMethods.listScenarios();
      setScenarios(data);
      // Load alerts for each scenario
      for (const s of data) {
        try {
          const alert = await apiMethods.getAlert(s.id);
          setScenarioAlerts(prev => ({ ...prev, [s.id]: alert }));
        } catch (e) {
          console.warn('Failed to load alert for', s.id);
        }
      }
    } catch (e) {
      console.error('Failed to load scenarios:', e);
    }
  };

  const handlePresetSubmit = async (e: React.MouseEvent) => {
    e.preventDefault();
    if (!selectedScenario || submitting) return;

    setSubmitting(true);
    setPipelineRunning(true);

    try {
      const alert = scenarioAlerts[selectedScenario] || { service: 'api', message: 'alert' };
      const result = await apiMethods.submitAlert({ alert, scenario_id: selectedScenario });
      setLastResult(result);
      setPipelineTraceId(result.trace_id);
      setPipelineRunning(false);
    } catch (err) {
      console.error('Submit failed:', err);
      alert('Failed to submit alert. Check console for details.');
      setPipelineRunning(false);
    } finally {
      setSubmitting(false);
    }
  };

  const handleCustomSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (submitting) return;

    let extra: Record<string, unknown> = {};
    try {
      extra = JSON.parse(extraFields || '{}');
    } catch {
      alert('Invalid JSON in extra fields');
      return;
    }

    setSubmitting(true);
    setPipelineRunning(true);

    try {
      const alertData = { ...customAlert, ...extra };
      const result = await apiMethods.submitAlert({ alert: alertData });
      setLastResult(result);
      setPipelineTraceId(result.trace_id);
      setPipelineRunning(false);
    } catch (err) {
      console.error('Submit failed:', err);
      alert('Failed to submit alert. Check console for details.');
      setPipelineRunning(false);
    } finally {
      setSubmitting(false);
    }
  };

  const selectedAlert = scenarioAlerts[selectedScenario] || { service: '', message: '' };

  return (
    <div className="space-y-6">
      <div className="page-header">
        <div>
          <h1 className="page-title">Alert Submission</h1>
          <p className="page-subtitle">Submit an alert for triage. Choose a preset scenario or provide custom alert data.</p>
        </div>
        {pipelineRunning && (
          <div className="alert alert-warning flex items-center gap-2">
            <Loader2 className="w-5 h-5 animate-spin" />
            <span>Pipeline running... <a href="/pipeline" className="underline">View Live Pipeline</a></span>
          </div>
        )}
      </div>

      <div className="grid grid-2 gap-6">
        {/* Scenario Presets */}
        <div className="card">
          <h2 className="text-lg font-semibold mb-4">Scenario Presets</h2>
          <div className="space-y-3">
            <select
              value={selectedScenario}
              onChange={(e) => setSelectedScenario(e.target.value)}
              className="w-full"
              disabled={submitting}
            >
              {SCENARIOS.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.id}: {s.name}
                </option>
              ))}
            </select>

            <div className="bg-slate-800/50 p-3 rounded border border-slate-700 max-h-48 overflow-auto">
              <pre className="text-xs text-slate-300">{JSON.stringify(selectedAlert, null, 2)}</pre>
            </div>

            <button
              onClick={handlePresetSubmit}
              disabled={submitting || !selectedScenario}
              className="btn btn-primary w-full"
            >
              {submitting ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin" />
                  Submitting...
                </>
              ) : (
                <>
                  <Send className="w-4 h-4" />
                  Submit Alert
                </>
              )}
            </button>
          </div>
        </div>

        {/* Custom Alert */}
        <div className="card">
          <h2 className="text-lg font-semibold mb-4">Custom Alert</h2>
          <form onSubmit={handleCustomSubmit} className="space-y-4">
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">Service</label>
              <input
                type="text"
                value={customAlert.service}
                onChange={(e: ChangeEvent<HTMLInputElement>) => setCustomAlert(prev => ({ ...prev, service: e.target.value }))}
                placeholder="api"
                disabled={submitting}
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">Message</label>
              <textarea
                value={customAlert.message}
                onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setCustomAlert(prev => ({ ...prev, message: e.target.value }))}
                placeholder="high error rate detected"
                rows={3}
                disabled={submitting}
              />
            </div>
            <div>
              <label className="block text-sm font-medium text-slate-300 mb-1">Extra Fields (JSON)</label>
              <textarea
                value={extraFields}
                onChange={(e: ChangeEvent<HTMLTextAreaElement>) => setExtraFields(e.target.value)}
                placeholder='{"key": "value"}'
                rows={4}
                disabled={submitting}
                className="font-mono text-sm"
              />
            </div>
            <button
              type="submit"
              disabled={submitting}
              className="btn btn-primary w-full"
            >
              {submitting ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin" />
                  Submitting...
                </>
              ) : (
                <>
                  <Send className="w-4 h-4" />
                  Submit Custom Alert
                </>
              )}
            </button>
          </form>
        </div>
      </div>

      {/* Last Result */}
      {lastResult && (
        <div className="card">
          <h2 className="text-lg font-semibold mb-4 flex items-center gap-2">
            <CheckCircle className="w-5 h-5 text-green-500" />
            Last Result
          </h2>
          <div className="grid grid-3 gap-4 mb-6">
            <div className="bg-slate-800/50 p-4 rounded border border-slate-700">
              <p className="text-xs text-slate-400 uppercase tracking-wider">Ticket ID</p>
              <p className="font-mono text-lg font-bold">{lastResult.ticket.ticket_id}</p>
            </div>
            <div className="bg-slate-800/50 p-4 rounded border border-slate-700">
              <p className="text-xs text-slate-400 uppercase tracking-wider">Severity</p>
              <p className="flex items-center gap-2">
                <span className={cn('badge', getSeverityClass(lastResult.ticket.severity))}>
                  {getSeverityIcon(lastResult.ticket.severity)} {lastResult.ticket.severity}
                </span>
              </p>
            </div>
            <div className="bg-slate-800/50 p-4 rounded border border-slate-700">
              <p className="text-xs text-slate-400 uppercase tracking-wider">Assignee</p>
              <p className="font-medium">{lastResult.ticket.assignee}</p>
            </div>
          </div>

          {lastResult.proposals.length > 0 && (
            <div className="mb-6">
              <h3 className="font-medium mb-3">Proposed Actions</h3>
              <div className="space-y-2">
                {lastResult.proposals.map((p) => (
                  <div key={p.action_type + p.target} className="flex items-center justify-between p-3 bg-slate-800/50 rounded border border-slate-700">
                    <div className="flex items-center gap-3">
                      <span className={cn('badge', getStatusClass(p.status))}>{p.status}</span>
                      <code className="text-sm">{p.action_type}</code>
                      <span className="text-slate-400">on</span>
                      <code className="text-sm">{p.target}</code>
                    </div>
                    <span className="text-xs text-slate-500">{p.runbook_id}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          <div className="grid grid-2 gap-4">
            <details className="group">
              <summary className="cursor-pointer font-medium text-slate-300 hover:text-slate-100 flex items-center gap-2">
                <Info className="w-4 h-4" />
                Full Ticket JSON
              </summary>
              <pre className="mt-2"><code>{JSON.stringify(lastResult.ticket, null, 2)}</code></pre>
            </details>
            <details className="group">
              <summary className="cursor-pointer font-medium text-slate-300 hover:text-slate-100 flex items-center gap-2">
                <Info className="w-4 h-4" />
                Full Result JSON
              </summary>
              <pre className="mt-2"><code>{JSON.stringify(lastResult, null, 2)}</code></pre>
            </details>
          </div>
        </div>
      )}
    </div>
  );
}
