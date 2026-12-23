import React, { useState } from 'react';
import { Routes, Route, Outlet } from 'react-router-dom';
import { AppProvider } from './context/AppContext';
import { Sidebar } from './Sidebar';
import { cn } from './lib/utils';

function Layout() {
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);

  return (
    <div className="min-h-screen bg-slate-950">
      <Sidebar collapsed={sidebarCollapsed} onToggle={() => setSidebarCollapsed(!sidebarCollapsed)} />
      <main
        className={cn(
          'main-content transition-all duration-300',
          sidebarCollapsed ? 'ml-16' : 'ml-64'
        )}
      >
        <Outlet />
      </main>
    </div>
  );
}

function App() {
  return (
    <AppProvider>
      <Layout>
        <Routes>
          <Route path="/" element={<Outlet />}>
            <Route index element={<AlertSubmissionPage />} />
            <Route path="pipeline" element={<LivePipelinePage />} />
            <Route path="tickets" element={<TicketDetailPage />} />
            <Route path="approvals" element={<ApprovalsQueuePage />} />
            <Route path="eval" element={<EvalScorecardPage />} />
          </Route>
        </Routes>
      </Layout>
    </AppProvider>
  );
}

// Page imports (lazy loaded would be better for production)
import { AlertSubmissionPage } from './pages/AlertSubmissionPage';
import { LivePipelinePage } from './pages/LivePipelinePage';
import { TicketDetailPage } from './pages/TicketDetailPage';
import { ApprovalsQueuePage } from './pages/ApprovalsQueuePage';
import { EvalScorecardPage } from './pages/EvalScorecardPage';

export default App;
