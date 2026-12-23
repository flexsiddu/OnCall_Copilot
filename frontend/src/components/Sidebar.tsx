import React from 'react';
import { NavLink, useLocation } from 'react-router-dom';
import { useApp } from '../context/AppContext';
import {
  AlertTriangle,
  Activity,
  FileText,
  CheckCircle2,
  BarChart3,
  Settings,
  ChevronLeft,
  ChevronRight,
} from 'lucide-react';
import { cn } from '../lib/utils';

const NAV_ITEMS = [
  { path: '/', label: 'Alert Submission', icon: AlertTriangle },
  { path: '/pipeline', label: 'Live Pipeline', icon: Activity },
  { path: '/tickets', label: 'Ticket Detail', icon: FileText },
  { path: '/approvals', label: 'Approvals Queue', icon: CheckCircle2 },
  { path: '/eval', label: 'Eval Scorecard', icon: BarChart3 },
];

export function Sidebar({ collapsed, onToggle }: { collapsed: boolean; onToggle: () => void }) {
  const location = useLocation();
  const { health, loadingHealth } = useApp();

  return (
    <aside
      className={cn(
        'sidebar transition-transform duration-300 ease-in-out z-50',
        collapsed ? 'w-16' : 'w-64'
      )}
      aria-label="Main navigation"
    >
      <div className="logo flex items-center justify-between p-4 border-b border-slate-700">
        {!collapsed && (
          <span className="logo-text flex items-center gap-2">
            <span className="logo-icon">🚨</span>
            <span className="font-bold text-slate-100">OnCall Copilot</span>
          </span>
        )}
        <button
          onClick={onToggle}
          className="p-1.5 rounded-lg hover:bg-slate-700 transition-colors flex-shrink-0"
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
          aria-expanded={!collapsed}
        >
          {collapsed ? <ChevronRight className="w-5 h-5 text-slate-400" /> : <ChevronLeft className="w-5 h-5 text-slate-400" />}
        </button>
      </div>

      <nav className="flex-1 overflow-y-auto p-3 space-y-1" role="navigation" aria-label="Main">
        {NAV_ITEMS.map((item) => {
          const isActive = location.pathname === item.path || (item.path !== '/' && location.pathname.startsWith(item.path));
          const Icon = item.icon;
          return (
            <NavLink
              key={item.path}
              to={item.path}
              className={cn(
                'nav-item flex items-center gap-3 px-3 py-2.5 rounded-lg transition-all duration-200',
                isActive
                  ? 'bg-slate-700/50 text-slate-100 border-l-2 border-blue-500'
                  : 'text-slate-400 hover:bg-slate-700/50 hover:text-slate-100',
                collapsed && 'justify-center px-2'
              )}
              title={collapsed ? item.label : undefined}
              aria-current={isActive ? 'page' : undefined}
            >
              <Icon className="w-5 h-5 flex-shrink-0" aria-hidden="true" />
              {!collapsed && <span className="font-medium">{item.label}</span>}
            </NavLink>
          );
        })}
      </nav>

      <div className="p-3 border-t border-slate-700">
        <div className={cn('text-xs text-slate-500 text-center', collapsed && 'hidden')}>
          {loadingHealth ? (
            <span className="flex items-center justify-center gap-1.5">
              <span className="w-3 h-3 rounded-full bg-blue-500 animate-pulse"></span>
              Checking API...
            </span>
          ) : health ? (
            <span className="flex items-center justify-center gap-1.5 text-slate-400">
              <span className="w-2 h-2 rounded-full bg-green-500"></span>
              API: Connected ({health.scenarios} scenarios)
            </span>
          ) : (
            <span className="flex items-center justify-center gap-1.5 text-red-400">
              <span className="w-2 h-2 rounded-full bg-red-500"></span>
              API: Disconnected
            </span>
          )}
        </div>
      </div>
    </aside>
  );
}
