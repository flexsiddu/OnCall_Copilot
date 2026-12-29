import React, { useState, useEffect } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useApp, apiMethods } from '../context/AppContext';
import type { Ticket } from '../services/api';
import { Loader2, Search, FileText, User, AlertTriangle, Clock, Info } from 'lucide-react';
import { cn, formatDateTime, getSeverityClass, getSeverityIcon, getStatusClass } from '../lib/utils';

export function TicketDetailPage() {
  const [searchParams, setSearchParams] = useSearchParams();
  const { lastResult } = useApp();
  const [ticketId, setTicketId] = useState(searchParams.get('id') || lastResult?.ticket?.ticket_id || '');
  const [ticket, setTicket] = useState<Ticket | null>(null);
  const [previousTickets, setPreviousTickets] = useState<Ticket[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Debounce the ticket lookup so typing in the search bar doesn't
  // trigger a fetch (and a loading/disabled toggle) on every keystroke.
  useEffect(() => {
    if (!ticketId) return;
    const timer = setTimeout(() => fetchTicket(ticketId), 350);
    return () => clearTimeout(timer);
  }, [ticketId]);

  const fetchTicket = async (id: string) => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiMethods.getTicket(id);
      setTicket(data);
      setError(null);
      // Load all tickets to find previous runs with the same trace_id
      const allTickets = await apiMethods.listTickets();
      const previous = allTickets.filter(t => t.trace_id === data.trace_id && t.ticket_id !== data.ticket_id);
      setPreviousTickets(previous);
    } catch (e) {
      setError('Failed to load ticket. Ticket may not exist.');
      console.error('Failed to fetch ticket:', e);
    } finally {
      setLoading(false);
    }
  };

  const handleSearch = (e: React.FormEvent) => {
    e.preventDefault();
    if (ticketId.trim()) {
      setSearchParams({ id: ticketId.trim() });
    }
  };

  if (!ticket) {
    return (
      <div className="space-y-6">
        <div className="page-header">
          <h1 className="page-title">Ticket Detail</h1>
          <p className="page-subtitle">View ticket details and trace timeline</p>
        </div>

        <form onSubmit={handleSearch} className="card flex flex-col sm:flex-row gap-4 items-end">
          <div className="flex-1">
            <label className="block text-sm font-medium text-slate-300 mb-1">Ticket ID</label>
            <div className="flex gap-2">
              <input
                type="text"
                value={ticketId}
                onChange={(e) => setTicketId(e.target.value)}
                placeholder="e.g., TKT-0001"
                className="flex-1"
              />
              <button type="submit" disabled={loading || !ticketId.trim()} className="btn btn-primary whitespace-nowrap">
                <Search className="w-4 h-4 mr-1" />
                Search
              </button>
            </div>
          </div>
        </form>

        {error && (
          <div className="alert alert-error">
            <AlertTriangle className="w-5 h-5" />
            <span>{error}</span>
          </div>
        )}

        {lastResult && (
          <div className="card">
            <h3 className="font-medium mb-3">Recent Ticket</h3>
            <button
              onClick={() => setTicketId(lastResult.ticket.ticket_id)}
              className="btn btn-secondary btn-sm"
            >
              Load {lastResult.ticket.ticket_id}
            </button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <form onSubmit={handleSearch} className="flex flex-col sm:flex-row gap-4 items-end">
        <div className="page-header flex-1">
          <h1 className="page-title">Ticket Detail</h1>
          <p className="page-subtitle">View ticket details and trace timeline</p>
        </div>
        <div className="flex gap-2">
          <input
            type="text"
            value={ticketId}
            onChange={(e) => setTicketId(e.target.value)}
            placeholder="e.g., TKT-0001"
            className="w-64"
          />
          <button type="submit" disabled={loading || !ticketId.trim()} className="btn btn-primary whitespace-nowrap">
            <Search className="w-4 h-4 mr-1" />
            Search
          </button>
        </div>
      </form>

      {loading && (
        <div className="card text-center py-8">
          <Loader2 className="w-8 h-8 mx-auto text-blue-500 animate-spin mb-3" />
          <p className="text-slate-400">Loading ticket...</p>
        </div>
      )}

      {error && (
        <div className="alert alert-error">
          <AlertTriangle className="w-5 h-5" />
          <span>{error}</span>
        </div>
      )}

      {ticket && (
        <div>
          <div className="card">
            <div className="flex flex-wrap items-center justify-between gap-4 mb-6">
              <div>
                <h2 className="text-xl font-bold">Ticket: {ticket.ticket_id}</h2>
                <p className="text-slate-400 text-sm">Trace: <code className="bg-slate-800 px-1.5 py-0.5 rounded text-xs">{ticket.trace_id}</code></p>
              </div>
              <div className="flex items-center gap-4 flex-wrap">
                <span className={cn('badge', getSeverityClass(ticket.severity))}>
                  {getSeverityIcon(ticket.severity)} {ticket.severity}
                </span>
                <span className="badge bg-slate-700 text-slate-300 capitalize">{ticket.status}</span>
              </div>
            </div>

            <div className="grid grid-4 gap-4 mb-6">
              <div className="bg-slate-800/50 p-4 rounded border border-slate-700">
                <p className="text-xs text-slate-400 uppercase tracking-wider flex items-center gap-1">
                  <FileText className="w-3 h-3" /> Title
                </p>
                <p className="font-medium">{ticket.title}</p>
              </div>
              <div className="bg-slate-800/50 p-4 rounded border border-slate-700">
                <p className="text-xs text-slate-400 uppercase tracking-wider flex items-center gap-1">
                  <User className="w-3 h-3" /> Assignee
                </p>
                <p className="font-medium">{ticket.assignee}</p>
              </div>
              <div className="bg-slate-800/50 p-4 rounded border border-slate-700">
                <p className="text-xs text-slate-400 uppercase tracking-wider flex items-center gap-1">
                  <Clock className="w-3 h-3" /> Created
                </p>
                <p className="font-mono text-sm">{ticket.created_at ? formatDateTime(ticket.created_at) : 'N/A'}</p>
              </div>
              <div className="bg-slate-800/50 p-4 rounded border border-slate-700">
                <p className="text-xs text-slate-400 uppercase tracking-wider flex items-center gap-1">
                  <Clock className="w-3 h-3" /> Updated
                </p>
                <p className="font-mono text-sm">{ticket.updated_at ? formatDateTime(ticket.updated_at) : 'N/A'}</p>
              </div>
            </div>

            {ticket.diagnosis && (
              <div className="card mb-6">
                <h3 className="font-semibold mb-4 flex items-center gap-2">
                  <Info className="w-5 h-5" />
                  Diagnosis
                </h3>
                <div className="space-y-3">
                  <div className="grid grid-3 gap-4">
                    <div>
                      <p className="text-xs text-slate-400 uppercase tracking-wider">Root Cause</p>
                      <p className="font-medium">{ticket.diagnosis.root_cause_category}</p>
                    </div>
                    <div>
                      <p className="text-xs text-slate-400 uppercase tracking-wider">Confidence</p>
                      <p className="font-medium">{Math.round(ticket.diagnosis.confidence * 100)}%</p>
                    </div>
                    <div>
                      <p className="text-xs text-slate-400 uppercase tracking-wider">Runbook</p>
                      <p className="font-mono text-sm">{ticket.diagnosis.runbook_id}</p>
                    </div>
                  </div>
                  <div>
                    <p className="text-xs text-slate-400 uppercase tracking-wider mb-1">Summary</p>
                    <p className="text-slate-300">{ticket.diagnosis.summary}</p>
                  </div>
                  {ticket.diagnosis.evidence.length > 0 && (
                    <div>
                      <p className="text-xs text-slate-400 uppercase tracking-wider mb-2">Evidence</p>
                      <ul className="space-y-1 text-sm text-slate-300">
                        {ticket.diagnosis.evidence.map((e, i) => (
                          <li key={i} className="flex items-start gap-2">
                            <span className="w-1.5 h-1.5 rounded-full bg-slate-600 mt-1.5 flex-shrink-0" />
                            {e}
                          </li>
                        ))}
                      </ul>
                    </div>
                  )}
                  {ticket.diagnosis.proposed_actions.length > 0 && (
                    <div>
                      <p className="text-xs text-slate-400 uppercase tracking-wider mb-2">Proposed Actions</p>
                      <div className="space-y-2">
                        {ticket.diagnosis.proposed_actions.map((p, i) => (
                          <div key={i} className="p-3 bg-slate-800/50 rounded border border-slate-700">
                            <div className="flex items-center justify-between">
                              <div className="flex items-center gap-2">
                                <span className={cn('badge', getStatusClass(p.status))}>{p.status}</span>
                                <code className="text-sm">{p.action_type}</code>
                                <span className="text-slate-400">on</span>
                                <code className="text-sm">{p.target}</code>
                              </div>
                              <span className="text-xs text-slate-500">{p.runbook_id}</span>
                            </div>
                            {p.risk_note && <p className="text-xs text-slate-500 mt-1">{p.risk_note}</p>}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>

          {previousTickets.length > 0 && (
            <div className="card">
              <h3 className="font-semibold mb-4 flex items-center gap-2">
                <Clock className="w-5 h-5" />
                Previous Runs (Same Trace)
              </h3>
              <div className="space-y-3">
                {previousTickets.map((t) => (
                  <div key={t.ticket_id} className="p-3 bg-slate-800/50 rounded border border-slate-700">
                    <div className="flex items-center justify-between gap-4">
                      <div>
                        <p className="font-medium">{t.ticket_id}</p>
                        <p className="text-xs text-slate-400 truncate">{t.title}</p>
                      </div>
                      <div className="flex items-center gap-2">
                        <span className={cn('badge', getSeverityClass(t.severity))}>
                          {t.severity}
                        </span>
                        <span className="badge bg-slate-700 text-slate-300 capitalize">{t.status}</span>
                      </div>
                      <button
                        onClick={() => setTicketId(t.ticket_id)}
                        className="btn btn-secondary btn-sm"
                      >
                        Load
                      </button>
                    </div>
                    <p className="text-xs text-slate-400 mt-2">
                      Created: {t.created_at ? formatDateTime(t.created_at) : 'N/A'}
                    </p>
                  </div>
                ))}
              </div>
            </div>
          )}

        </div>
      )}
    </div>
  );
}
