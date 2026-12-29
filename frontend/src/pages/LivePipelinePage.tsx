import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useApp, apiMethods } from '../context/AppContext';
import { Loader2, CheckCircle, RefreshCw, Trash2, ChevronDown, ExternalLink } from 'lucide-react';
import { cn, getSeverityClass, getSeverityIcon } from '../lib/utils';

interface TraceEvent {
  time: string;
  agent: string;
  type: string;
  status: string;
  details: string;
  timestamp: string;
}

export function LivePipelinePage() {
  const { lastResult, pipelineRunning, pipelineTraceId, setPipelineTraceId } = useApp();
  const navigate = useNavigate();
  const [traceEvents, setTraceEvents] = useState<TraceEvent[]>([]);
  const [loading, setLoading] = useState(false);
  const [autoRefresh, setAutoRefresh] = useState(true);
  const [expandedEvents, setExpandedEvents] = useState<Set<number>>(new Set());

  const traceId = pipelineTraceId || lastResult?.trace_id;

  useEffect(() => {
    if (traceId) {
      fetchTrace();
    }
  }, [traceId]);

  useEffect(() => {
    if (!autoRefresh || !pipelineRunning || !traceId) return;
    const interval = setInterval(() => fetchTrace(), 3000);
    return () => clearInterval(interval);
  }, [autoRefresh, pipelineRunning, traceId]);

  const fetchTrace = async () => {
    try {
      setLoading(true);
      const state = await apiMethods.getSystemState();
      const executions = state.executions || [];
      // Map executions to trace events sorted by timestamp (newest first)
      const events = executions
        .map((e: any) => ({
          time: e.timestamp ? new Date(e.timestamp).toLocaleTimeString('en-US', { hour12: false }) : '--:--:--',
          agent: 'Approval Gate',
          type: e.action_type || 'action',
          status: e.status || 'OK',
          details: `${e.action_type} on ${e.target}${
            e.runbook_id ? ` (runbook: ${e.runbook_id})` : ''
          }`,
          timestamp: e.timestamp || '',
        }))
        .sort((a: any, b: any) => (b.timestamp || '').localeCompare(a.timestamp || ''));
      setTraceEvents(events);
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
          {lastResult && (
            <button
              onClick={() => navigate(`/tickets?id=${lastResult.ticket.ticket_id}`)}
              className="mt-2 btn btn-secondary btn-sm"
            >
              <ExternalLink className="w-3 h-3 mr-1" /> View Ticket Details
            </button>
          )}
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
            onClick={() => fetchTrace()}
            disabled={loading}
            className="btn btn-secondary btn-sm"
          >
            <RefreshCw className={cn('w-4 h-4', loading && 'animate-spin')} />
            Refresh
          </button>
          <button
            onClick={() => {
              setPipelineTraceId(null);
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
          <span className="text-sm text-slate-400">{traceEvents.length} events</span>
        </div>
        {traceEvents.length === 0 && (
          <div className="text-center py-8 text-slate-400">
            <p>No trace events yet. Submit an alert to see pipeline activity here.</p>
          </div>
        )}
        <div className="space-y-1 max-h-96 overflow-y-auto">
          {traceEvents.map((event, index) => (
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
