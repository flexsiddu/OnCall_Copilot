import React, { createContext, useContext, useState, useEffect, ReactNode } from 'react';
import { api } from '../services/api';
import type { HealthResponse, ApproveRejectRequest } from '../services/api';
import type { Ticket, Proposal, TriageResult, Scenario } from '../services/api';

interface AppContextType {
  health: HealthResponse | null;
  loadingHealth: boolean;
  lastResult: TriageResult | null;
  pipelineRunning: boolean;
  setPipelineRunning: (running: boolean) => void;
  pipelineTraceId: string | null;
  setPipelineTraceId: (id: string | null) => void;
  approverKey: string;
  setApproverKey: (key: string) => void;
  approveProposal: (id: string) => Promise<void>;
  rejectProposal: (id: string) => Promise<void>;
  refreshHealth: () => Promise<void>;
  setLastResult: (result: TriageResult | null) => void;
}

const AppContext = createContext<AppContextType | null>(null);

export function AppProvider({ children }: { children: ReactNode }) {
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [loadingHealth, setLoadingHealth] = useState(true);
  const [lastResult, setLastResult] = useState<TriageResult | null>(null);
  const [pipelineRunning, setPipelineRunning] = useState(false);
  const [pipelineTraceId, setPipelineTraceId] = useState<string | null>(null);
  const [approverKey, setApproverKey] = useState('alex-test-key-123');

  const refreshHealth = async () => {
    try {
      const data = await api.health();
      setHealth(data);
    } catch (e) {
      console.error('Failed to fetch health:', e);
      setHealth({ status: 'error', scenarios: 0, roster_members: 0 });
    } finally {
      setLoadingHealth(false);
    }
  };

  const approveProposal = async (id: string) => {
    try {
      const data: ApproveRejectRequest = { approver: 'human' };
      await apiMethods.approveProposal(id, data);
      // Refresh will happen via the component that called this
    } catch (e) {
      console.error('Failed to approve:', e);
      throw e;
    }
  };

  const rejectProposal = async (id: string) => {
    try {
      const data: ApproveRejectRequest = { approver: 'human' };
      await apiMethods.rejectProposal(id, data);
    } catch (e) {
      console.error('Failed to reject:', e);
      throw e;
    }
  };

  useEffect(() => {
    refreshHealth();
    const interval = setInterval(refreshHealth, 30000);
    return () => clearInterval(interval);
  }, []);

  return (
    <AppContext.Provider
      value={{
        health,
        loadingHealth,
        lastResult,
        pipelineRunning,
        setPipelineRunning,
        pipelineTraceId,
        setPipelineTraceId,
        approverKey,
        setApproverKey,
        approveProposal,
        rejectProposal,
        refreshHealth,
        setLastResult,
      }}
    >
      {children}
    </AppContext.Provider>
  );
}

export function useApp() {
  const context = useContext(AppContext);
  if (!context) throw new Error('useApp must be used within AppProvider');
  return context;
}

// Re-export apiMethods for use in components
import { apiMethods } from '../services/api';
export { apiMethods };
