import React, { useEffect, useState } from 'react';
import { useApp, apiMethods } from '../context/AppContext';
import type { TriageResult, Proposal } from '../services/api';
import { Loader2, CheckCircle, XCircle, Clock, RefreshCw, Trash2, ChevronDown, ChevronUp } from 'lucide-react';
import { cn, formatTimestamp, getSeverityClass, getStatusClass, getSeverityIcon } from '../lib/utils';

export function LivePipelinePage() {
  const { lastResult, pipelineRunning, pipelineTraceId, setPipelineTraceId } = useApp();
  const [traceEvents, setTraceEvents] = useState<unknown[]>([]);
  const [loading, setLoading] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [expandedEvents, setExpandedEvents] = useState<Set<number>>(new Set());

  const traceId = pipelineTraceId || lastResult?.trace_id;

  useEffect(() => {
    if (traceId) {
      fetchTrace(traceId);
    }
  }, [traceId]);

  useEffect(() => {
    if (!autoRefresh || !pipelineRunning || !traceId) return;
    const interval = setInterval(() => fetchTrace(traceId), 3000);
    return () => clearInterval(interval);
  }, [autoRefresh, pipelineRunning, traceId]);

  const fetchTrace = async (id: string) => {
    try {
      setLoading(true);
      const response = await fetch('/api/mock/system/state'); // We'll need a proper trace endpoint
      // For now, we'll use a placeholder
    } catch (e) {
      console.error('Failed to fetch trace:', e);
    } finally {
      setLoading(false);
    }
  };

  if (!traceId) {
    return (
      <div className="card text-center py-16">
        <Loader2 className="w-16 h-16 mx-auto text-slate-500 mb-4 animate-spin" />
        <h2 className="text-xl font-semibold mb-2">No Active Pipeline</h2>
        <p className="text-slate-400 mb-6">Submit an alert from the <a href="/" className="text-blue-400 hover:underline">Alert Submission</a> page to see the live pipeline.</p>
        {pipelineRunning && (
          <div className="mt-4 text-amber-400">Pipeline is running...</div>
        )}
      </div>
    );
  }

  // For demo, we'll show a mock trace timeline
  const mockEvents = [
    { time: '10:30:15.123', agent: 'Input Guard', type: 'sanitize', status: 'OK', details: 'Alert sanitized, no injections found' },
    { time: '10:30:16.456', agent: 'Classifier Agent', type: 'model_call', status: 'OK', details: 'Severity: High, Confidence: 0.88' },
    { time: '10:30:18.789', agent: 'Diagnosis Agent', type: 'get_logs', status: 'OK', details: 'Fetched 15 log entries' },
    { time: '10:30:20.012', agent: 'Diagnosis Agent', type: 'get_metrics', status: 'OK', details: 'DB connections at 93%' },
    { time: '10:30:22.345', agent: 'Diagnosis Agent', type: 'search_runbooks', status: 'OK', details: 'Found: db-connection-pool' },
    { time: '10:30:24.567', agent: 'Diagnosis Agent', type: 'propose_action', status: 'OK', details: 'Proposed: restart_instance on api-1' },
    { time: '10:30:26.789', agent: 'Ticket Creator', type: 'create_ticket', status: 'OK', details: 'Created TKT-0001, assigned to Alex Kim' },
    { time: '10:30:28.901', agent: 'Approval Gate', type: 'evaluate', status: 'OK', details: 'Proposal pending (High severity)' },
  ];

  const toggleExpand = (index: number) => {
    setExpandedEvents(prev => {
      const next = new Set(prev);
      if (next.has(index)) next.delete(index);
      else next.add(index);
      return next;
    });
  };

  return (
    <div className="space-y-6">
      <div className="page-header flex flex-wrap gap-4">
        <div>
          <h1 className="page-title">Live Pipeline</h1>
          <p className="page-subtitle">Trace ID: <code className="bg-slate-800 px-2 py-1 rounded text-sm">{traceId}</code></p>
        </div>
        <div className="flex items-center gap-3 ml-auto">
          <label className="flex items-center gap-2 text-sm text-slate-300 cursor-pointer">
            <input
              type="checkbox"
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.target.checked)}
              className="w-4 h-4 accent-blue-500"
            />
            Auto-refresh (3s)
          </label>
          {pipelineRunning && (
            <span className="badge badge-pending flex items-center gap-1.5">
              <Loader2 className="w-3 h-3 animate-spin" />
              Pipeline Running
            </span>
          )}
          {!pipelineRunning && lastResult && (
            <span className="badge badge-approved flex items-center gap-1.5">
              <CheckCircle className="w-3 h-3" />
              Completed
            </span>
          )}
          <button
            onClick={() => fetchTrace(traceId)}
            disabled={loading}
            className="btn btn-secondary btn-sm"
          >
            <RefreshCw className={cn('w-4 h-4', loading && 'animate-spin')} />
            Refresh
          </button>
          <button
            onClick={() => {
              setPipelineTraceId(null);
              // Note: In real app, we'd clear session state via context
            }}
            className="btn btn-secondary btn-sm"
          >
            <Trash2 className="w-4 h-4" />
            Clear
          </button>
        </div>
      </div>

      {/* Pipeline Status */}
      {pipelineRunning && (
        <div className="alert alert-warning flex items-center gap-3">
          <Loader2 className="w-6 h-6 animate-spin text-amber-500" />
          <div>
            <p className="font-medium">Pipeline in progress...</p>
            <p className="text-sm">Waiting for triage to complete. Check back shortly.</p>
          </div>
        </div>
      )}

      {!pipelineRunning && lastResult && (
        <div className="alert alert-success flex items-center gap-3">
          <CheckCircle className="w-6 h-6 text-green-500" />
          <div>
            <p className="font-medium">Pipeline completed successfully</p>
            <p className="text-sm">Ticket <strong>{lastResult.ticket.ticket_id}</strong> created with severity <span className={cn('badge', getSeverityClass(lastResult.ticket.severity))}>{lastResult.ticket.severity}</span></p>
          </div>
        </div>
      )}

      {/* Trace Timeline */}
      <div className="card">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-lg font-semibold">Trace Timeline</h2>
          <span className="text-sm text-slate-400">{mockEvents.length} events</span>
        </div>
        <div className="space-y-1 max-h-96 overflow-y-auto">
          {mockEvents.map((event, index) => (
            <div
              key={index}
              className={cn(
                'border border-slate-700 rounded-lg overflow-hidden transition-all',
                expandedEvents.has(index) && 'shadow-lg shadow-blue-500/10 border-blue-500/30'
              )}
            >
              <button
                onClick={() => toggleExpand(index)}
                className="w-full flex items-center gap-3 p-3 hover:bg-slate-800/50 text-left"
              >
                <span className="w-20 text-slate-500 font-mono text-xs">{event.time}</span>
                <span className={cn('badge badge-approved', event.status === 'Error' && 'badge-rejected')}>
                  {event.agent}
                </span>
                <span className="text-slate-400 text-sm">{event.type}</span>
                <span className="flex-1 text-slate-300 text-sm truncate">{event.details}</span>
                <span className={cn('badge', getSeverityClass(event.status))}>
                  {event.status}
                </span>
                <ChevronDown
                  className={cn('w-4 h-4 text-slate-500 transition-transform', expandedEvents.has(index) && 'rotate-180')}
                />
              </button>
              {expandedEvents.has(index) && (
                <div className="border-t border-slate-700 p-4 bg-slate-900/50">
                  <pre className="text-xs text-slate-300 overflow-auto">
                    {JSON.stringify(event, null, 2)}
                  </pre>
                </div>
              )}
            </div>
          ))}
        </div>
      </div>

      {/* Current Ticket */}
      {lastResult && (
        <div className="card">
          <h2 className="text-lg font-semibold mb-4">Current Ticket</h2>
          <div className="grid grid-4 gap-4 mb-4">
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
              <p className="text-xs text-slate-400 uppercase tracking-wider">Status</p>
              <p className="font-medium capitalize">{lastResult.ticket.status}</p>
            </div>
            <div className="bg-slate-800/50 p-4 rounded border border-slate-700">
              <p className="text-xs text-slate-400 uppercase tracking-wider">Assignee</p>
              <p className="font-medium">{lastResult.ticket.assignee}</p>
            </div>
          </div>

          <div className="grid grid-2 gap-4">
            <details>
              <summary className="cursor-pointer font-medium text-slate-300 hover:text-slate-100">Full Ticket JSON</summary>
              <pre className="mt-2"><code>{JSON.stringify(lastResult.ticket, null, 2)}</code></pre>
            </details>
            <details>
              <summary className="cursor-pointer font-medium text-slate-300 hover:text-slate-100">Full Trace JSON</summary>
              <pre className="mt-2"><code>{JSON.stringify(lastResult, null, 2)}</code></pre>
            </details>
          </div>
        </div>
      )}
    </div>
  );
}
