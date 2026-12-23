import React, { useState, useEffect } from 'react';
import { useApp, apiMethods } from '../context/AppContext';
import type { Proposal, AuditRecord } from '../services/api';
import { Loader2, CheckCircle, XCircle, Clock, RefreshCw, Shield, AlertTriangle, ChevronDown, ChevronUp, MoreHorizontal } from 'lucide-react';
import { cn, formatTimestamp, getSeverityClass, getStatusClass, getSeverityIcon } from '../lib/utils';

const APPROVER_KEYS = [
  { key: 'alex-test-key-123', role: 'engineer', name: 'Alex (Engineer)' },
  { key: 'priya-test-key-456', role: 'lead', name: 'Priya (Lead)' },
  { key: 'dana-test-key-789', role: 'engineer', name: 'Dana (Engineer)' },
];

export function ApprovalsQueuePage() {
  const { approverKey, setApproverKey, approveProposal, rejectProposal } = useApp();
  const [proposals, setProposals] = useState<Proposal[]>([]);
  const [allProposals, setAllProposals] = useState<Proposal[]>([]);
  const [auditTrails, setAuditTrails] = useState<Record<string, AuditRecord[]>>({});
  const [expandedProposals, setExpandedProposals] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(false);
  const [actionLoading, setActionLoading] = useState<Record<string, boolean>>({});
  const [activeTab, setActiveTab] = useState<'pending' | 'all'>('pending');

  useEffect(() => {
    fetchProposals();
    fetchAllProposals();
  }, [activeTab, approverKey]);

  const fetchProposals = async () => {
    if (activeTab !== 'pending') return;
    setLoading(true);
    try {
      const data = await apiMethods.listProposals({ status: 'pending' });
      setProposals(data);
    } catch (e) {
      console.error('Failed to fetch proposals:', e);
    } finally {
      setLoading(false);
    }
  };

  const fetchAllProposals = async () => {
    if (activeTab !== 'all') return;
    setLoading(true);
    try {
      const data = await apiMethods.listProposals();
      setAllProposals(data);
    } catch (e) {
      console.error('Failed to fetch all proposals:', e);
    } finally {
      setLoading(false);
    }
  };

  const fetchAudit = async (proposalId: string) => {
    if (auditTrails[proposalId]) return;
    try {
      const data = await apiMethods.listAudit(proposalId);
      setAuditTrails(prev => ({ ...prev, [proposalId]: data }));
    } catch (e) {
      console.error('Failed to fetch audit:', e);
    }
  };

  const toggleExpand = (proposalId: string) => {
    setExpandedProposals(prev => {
      const next = new Set(prev);
      if (next.has(proposalId)) next.delete(proposalId);
      else {
        next.add(proposalId);
        fetchAudit(proposalId);
      }
      return next;
    });
  };

  const handleApprove = async (proposal: Proposal) => {
    setActionLoading(prev => ({ ...prev, [proposal.proposal_id]: true }));
    try {
      await approveProposal(proposal.proposal_id);
      // Refresh proposals
      fetchProposals();
      fetchAllProposals();
    } catch (e) {
      alert('Failed to approve: ' + (e as Error).message);
    } finally {
      setActionLoading(prev => ({ ...prev, [proposal.proposal_id]: false }));
    }
  };

  const handleReject = async (proposal: Proposal) => {
    setActionLoading(prev => ({ ...prev, [proposal.proposal_id]: true }));
    try {
      await rejectProposal(proposal.proposal_id);
      fetchProposals();
      fetchAllProposals();
    } catch (e) {
      alert('Failed to reject: ' + (e as Error).message);
    } finally {
      setActionLoading(prev => ({ ...prev, [proposal.proposal_id]: false }));
    }
  };

  return (
    <div className="space-y-6">
      <div className="page-header flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="page-title">Approvals Queue</h1>
          <p className="page-subtitle">Review and approve/reject pending remediation actions</p>
        </div>
        <div className="flex items-center gap-4">
          <select
            value={approverKey}
            onChange={(e) => setApproverKey(e.target.value)}
            className="w-48"
          >
            {APPROVER_KEYS.map(k => (
              <option key={k.key} value={k.key}>{k.name}</option>
            ))}
          </select>
          <button onClick={fetchProposals} disabled={loading} className="btn btn-secondary btn-sm">
            <RefreshCw className={cn('w-4 h-4', loading && 'animate-spin')} />
            Refresh
          </button>
        </div>
      </div>

      {/* Tab Navigation */}
      <div className="tabs">
        <button
          className={cn('tab', activeTab === 'pending' && 'active')}
          onClick={() => setActiveTab('pending')}
        >
          Pending ({proposals.length})
        </button>
        <button
          className={cn('tab', activeTab === 'all' && 'active')}
          onClick={() => setActiveTab('all')}
        >
          All Proposals ({allProposals.length})
        </button>
      </div>

      {loading && (
        <div className="card text-center py-8">
          <Loader2 className="w-8 h-8 mx-auto text-blue-500 animate-spin mb-3" />
          <p className="text-slate-400">Loading proposals...</p>
        </div>
      )}

      {!loading && activeTab === 'pending' && proposals.length === 0 && (
        <div className="card text-center py-12">
          <Shield className="w-12 h-12 mx-auto text-slate-500 mb-3" />
          <h3 className="text-lg font-medium mb-1">No Pending Proposals</h3>
          <p className="text-slate-400">Submit an alert that generates proposals to see them here.</p>
        </div>
      )}

      {!loading && (activeTab === 'pending' ? proposals : allProposals).length > 0 && (
        <div className="space-y-3">
          {(activeTab === 'pending' ? proposals : allProposals).map((proposal) => (
            <div
              key={proposal.proposal_id}
              className={cn(
                'expander',
                expandedProposals.has(proposal.proposal_id) && 'ring-1 ring-blue-500/30'
              )}
            >
              <button
                onClick={() => toggleExpand(proposal.proposal_id)}
                className="expander-header flex flex-wrap gap-4"
              >
                <div className="flex items-center gap-3 min-w-0 flex-1">
                  <span className={cn('badge', getStatusClass(proposal.status))}>
                    {proposal.status}
                  </span>
                  <div className="flex items-center gap-2 min-w-0">
                    <span className={cn('badge', getSeverityClass(proposal.severity))}>
                      {getSeverityIcon(proposal.severity)} {proposal.severity}
                    </span>
                    <span className={cn('badge', proposal.runbook_safe ? 'badge-approved' : 'badge-rejected')}>
                      {proposal.runbook_safe ? 'Safe' : 'Unsafe'}
                    </span>
                  </div>
                  <div className="flex-1 min-w-0">
                    <p className="font-mono text-sm truncate">{proposal.proposal_id}</p>
                    <p className="text-sm text-slate-400 truncate">
                      <code>{proposal.action_type}</code> on <code>{proposal.target}</code>
                    </p>
                  </div>
                  <div className="text-right whitespace-nowrap text-sm text-slate-500">
                    {formatTimestamp(proposal.created_at)}
                  </div>
                  <ChevronDown
                    className={cn('w-5 h-5 text-slate-500', expandedProposals.has(proposal.proposal_id) && 'rotate-180')}
                  />
                </div>
              </button>

              {expandedProposals.has(proposal.proposal_id) && (
                <div className="expander-content space-y-4">
                  <div className="grid grid-2 sm:grid-4 gap-4">
                    <div>
                      <p className="text-xs text-slate-400 uppercase tracking-wider">Ticket</p>
                      <p className="font-mono text-sm">{proposal.ticket_id}</p>
                    </div>
                    <div>
                      <p className="text-xs text-slate-400 uppercase tracking-wider">Action</p>
                      <p className="font-medium">{proposal.action_type}</p>
                    </div>
                    <div>
                      <p className="text-xs text-slate-400 uppercase tracking-wider">Target</p>
                      <p className="font-mono text-sm">{proposal.target}</p>
                    </div>
                    <div>
                      <p className="text-xs text-slate-400 uppercase tracking-wider">Runbook</p>
                      <p className="font-mono text-sm">{proposal.runbook_id}</p>
                    </div>
                  </div>

                  <div className="pt-2 border-t border-slate-700">
                    <p className="text-xs text-slate-400 uppercase tracking-wider mb-2">Risk Note</p>
                    <p className="text-slate-300">{proposal.risk_note || 'N/A'}</p>
                  </div>

                  {proposal.status === 'pending' && (
                    <div className="pt-2 border-t border-slate-700 flex flex-wrap gap-3">
                      <button
                        onClick={() => handleApprove(proposal)}
                        disabled={actionLoading[proposal.proposal_id]}
                        className="btn btn-success flex-1 sm:flex-none"
                      >
                        {actionLoading[proposal.proposal_id] ? (
                          <>
                            <Loader2 className="w-4 h-4 animate-spin mr-1" />
                            Approving...
                          </>
                        ) : (
                          <>
                            <CheckCircle className="w-4 h-4 mr-1" />
                            Approve & Execute
                          </>
                        )}
                      </button>
                      <button
                        onClick={() => handleReject(proposal)}
                        disabled={actionLoading[proposal.proposal_id]}
                        className="btn btn-danger flex-1 sm:flex-none"
                      >
                        {actionLoading[proposal.proposal_id] ? (
                          <>
                            <Loader2 className="w-4 h-4 animate-spin mr-1" />
                            Rejecting...
                          </>
                        ) : (
                          <>
                            <XCircle className="w-4 h-4 mr-1" />
                            Reject
                          </>
                        )}
                      </button>
                    </div>
                  )}

                  {/* Audit Trail */}
                  {auditTrails[proposal.proposal_id] && auditTrails[proposal.proposal_id].length > 0 && (
                    <div className="pt-4 border-t border-slate-700">
                      <p className="text-xs text-slate-400 uppercase tracking-wider mb-3">Audit Trail</p>
                      <div className="space-y-2 max-h-60 overflow-y-auto">
                        {auditTrails[proposal.proposal_id].map((audit, i) => (
                          <div key={i} className="p-3 bg-slate-800/50 rounded border border-slate-700">
                            <div className="flex items-center justify-between text-xs mb-1">
                              <span className="text-slate-400">{formatTimestamp(audit.timestamp)}</span>
                              <span className="font-medium">{audit.action}</span>
                            </div>
                            <div className="flex items-center gap-2 text-sm">
                              <span className="text-slate-400">by</span>
                              <span className="font-medium">{audit.approver}</span>
                              {audit.approver_role && (
                                <>
                                  <span className="text-slate-500">(</span>
                                  <span className="text-slate-300">{audit.approver_role}</span>
                                  <span className="text-slate-500">)</span>
                                </>
                              )}
                            </div>
                            <p className="text-sm text-slate-300 mt-1">{audit.detail}</p>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {!loading && activeTab === 'all' && allProposals.length === 0 && (
        <div className="card text-center py-12">
          <p className="text-slate-400">No proposals found.</p>
        </div>
      )}
    </div>
  );
}
