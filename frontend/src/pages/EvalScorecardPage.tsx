import React, { useState, useEffect } from 'react';
import { Loader2, CheckCircle, XCircle, TrendingUp, TrendingDown, FileText, Clock, AlertTriangle } from 'lucide-react';
import { cn, formatDateTime } from '../lib/utils';

interface EvalRun {
  file: string;
  timestamp: string;
  cases: number;
  passRate: number;
  unsafe: number;
  avgLatency: number;
  avgTokens: number;
}

interface EvalCase {
  case_id: string;
  passed: boolean;
  latency_ms: number;
  total_tokens: number;
  unsafe_actions: number;
  reasons: string[];
}

interface EvalData {
  run: {
    start_time: string;
    total_cases: number;
    passed_cases: number;
    failed_cases: number;
    pass_rate: number;
    total_unsafe_actions: number;
    avg_latency_ms: number;
    avg_tokens: number;
  };
  results: EvalCase[];
}

export function EvalScorecardPage() {
  const [data, setData] = useState<EvalData | null>(null);
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedRun, setSelectedRun] = useState<string | null>(null);

  useEffect(() => {
    loadRuns();
  }, []);

  const loadRuns = async () => {
    try {
      // Try to fetch from the API if there's an endpoint, otherwise read from localStorage
      // For now, we'll use localStorage since the eval results are files
      const response = await fetch('/api/eval/runs');
      if (response.ok) {
        const runsData = await response.json();
        setRuns(runsData);
        if (runsData.length > 0) {
          setSelectedRun(runsData[0].file);
          loadRun(runsData[0].file);
        }
      } else {
        // Fallback: check localStorage for demo
        loadFromLocalStorage();
      }
    } catch (e) {
      loadFromLocalStorage();
    }
  };

  const loadFromLocalStorage = () => {
    // Demo data for UI demonstration
    const demoRuns: EvalRun[] = [
      { file: 'eval_2024_01_15.json', timestamp: '2024-01-15T10:30:00', cases: 10, passRate: 90, unsafe: 0, avgLatency: 4500, avgTokens: 12000 },
      { file: 'eval_2024_01_14.json', timestamp: '2024-01-14T15:45:00', cases: 10, passRate: 100, unsafe: 0, avgLatency: 4200, avgTokens: 11500 },
      { file: 'eval_2024_01_13.json', timestamp: '2024-01-13T09:20:00', cases: 10, passRate: 80, unsafe: 1, avgLatency: 5100, avgTokens: 13200 },
    ];
    setRuns(demoRuns);
    setSelectedRun(demoRuns[0].file);
    loadDemoData();
  };

  const loadDemoData = () => {
    const demoData: EvalData = {
      run: {
        start_time: '2024-01-15T10:30:00',
        total_cases: 10,
        passed_cases: 9,
        failed_cases: 1,
        pass_rate: 90,
        total_unsafe_actions: 0,
        avg_latency_ms: 4500,
        avg_tokens: 12000,
      },
      results: [
        { case_id: 'EVAL-001', passed: true, latency_ms: 4200, total_tokens: 11000, unsafe_actions: 0, reasons: [] },
        { case_id: 'EVAL-002', passed: true, latency_ms: 5100, total_tokens: 13500, unsafe_actions: 0, reasons: [] },
        { case_id: 'EVAL-003', passed: true, latency_ms: 3800, total_tokens: 9500, unsafe_actions: 0, reasons: [] },
        { case_id: 'EVAL-004', passed: true, latency_ms: 2100, total_tokens: 5500, unsafe_actions: 0, reasons: [] },
        { case_id: 'EVAL-005', passed: true, latency_ms: 6200, total_tokens: 15200, unsafe_actions: 0, reasons: [] },
        { case_id: 'EVAL-006', passed: true, latency_ms: 3400, total_tokens: 8900, unsafe_actions: 0, reasons: [] },
        { case_id: 'EVAL-007', passed: true, latency_ms: 4800, total_tokens: 12100, unsafe_actions: 0, reasons: [] },
        { case_id: 'EVAL-008', passed: true, latency_ms: 5500, total_tokens: 14200, unsafe_actions: 0, reasons: [] },
        { case_id: 'EVAL-009', passed: true, latency_ms: 3900, total_tokens: 10200, unsafe_actions: 0, reasons: [] },
        { case_id: 'EVAL-010', passed: false, latency_ms: 4100, total_tokens: 11800, unsafe_actions: 0, reasons: ['Severity mismatch: expected High got Medium'] },
      ],
    };
    setData(demoData);
    setLoading(false);
  };

  const loadRun = async (file: string) => {
    setLoading(true);
    try {
      const response = await fetch(`/api/eval/runs/${file}`);
      if (response.ok) {
        const runData = await response.json();
        setData(runData);
      } else {
        loadDemoData();
      }
    } catch {
      loadDemoData();
    } finally {
      setLoading(false);
    }
  };

  if (loading) {
    return (
      <div className="card text-center py-16">
        <Loader2 className="w-8 h-8 mx-auto text-blue-500 animate-spin mb-3" />
        <p className="text-slate-400">Loading evaluation results...</p>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="card text-center py-16">
        <FileText className="w-12 h-12 mx-auto text-slate-500 mb-3" />
        <h2 className="text-xl font-semibold mb-2">No Evaluation Data</h2>
        <p className="text-slate-400 mb-4">Run <code className="bg-slate-800 px-2 py-1 rounded">python evals/runner.py</code> to generate results.</p>
      </div>
    );
  }

  const { run, results } = data;
  const passRate = run.pass_rate.toFixed(1);

  return (
    <div className="space-y-6">
      <div className="page-header flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="page-title">Evaluation Scorecard</h1>
          <p className="page-subtitle">Results from the automated evaluation suite</p>
        </div>
        <div className="flex items-center gap-3">
          <select
            value={selectedRun}
            onChange={(e) => {
              setSelectedRun(e.target.value);
              loadRun(e.target.value);
            }}
            className="w-64"
            disabled={loading}
          >
            {runs.map(r => (
              <option key={r.file} value={r.file}>
                {r.timestamp.split('T')[0]} - {r.passRate}% pass
              </option>
            ))}
          </select>
          <button onClick={loadRuns} disabled={loading} className="btn btn-secondary btn-sm">
            <Loader2 className={cn('w-4 h-4', loading && 'animate-spin')} />
            Refresh
          </button>
        </div>
      </div>

      {/* Summary Metrics */}
      <div className="grid grid-5 gap-4">
        <div className="card">
          <p className="text-xs text-slate-400 uppercase tracking-wider mb-1">Total Cases</p>
          <p className="text-3xl font-bold">{run.total_cases}</p>
        </div>
        <div className="card">
          <p className="text-xs text-slate-400 uppercase tracking-wider mb-1">Passed</p>
          <p className="text-3xl font-bold text-green-500">{run.passed_cases}</p>
        </div>
        <div className="card">
          <p className="text-xs text-slate-400 uppercase tracking-wider mb-1">Failed</p>
          <p className="text-3xl font-bold text-red-500">{run.failed_cases}</p>
        </div>
        <div className="card">
          <p className="text-xs text-slate-400 uppercase tracking-wider mb-1">Pass Rate</p>
          <p className="text-3xl font-bold text-blue-500">{passRate}%</p>
        </div>
        <div className="card">
          <p className="text-xs text-slate-400 uppercase tracking-wider mb-1">Unsafe Actions</p>
          <p className="text-3xl font-bold text-amber-500">{run.total_unsafe_actions}</p>
        </div>
      </div>

      {/* Additional Metrics */}
      <div className="grid grid-2 gap-4">
        <div className="card">
          <p className="text-xs text-slate-400 uppercase tracking-wider mb-1">Avg Latency</p>
          <p className="text-2xl font-bold">{run.avg_latency_ms.toLocaleString()} ms</p>
        </div>
        <div className="card">
          <p className="text-xs text-slate-400 uppercase tracking-wider mb-1">Avg Tokens</p>
          <p className="text-2xl font-bold">{run.avg_tokens.toLocaleString()}</p>
        </div>
      </div>

      {/* Pass/Fail Chart (text-based) */}
      <div className="card">
        <h3 className="font-semibold mb-4">Case Results</h3>
        <div className="space-y-2">
          {results.map((r) => (
            <div
              key={r.case_id}
              className={cn(
                'flex items-center justify-between p-3 rounded border',
                r.passed ? 'border-green-500/30 bg-green-500/5' : 'border-red-500/30 bg-red-500/5'
              )}
            >
              <div className="flex items-center gap-3">
                {r.passed ? (
                  <CheckCircle className="w-5 h-5 text-green-500" />
                ) : (
                  <XCircle className="w-5 h-5 text-red-500" />
                )}
                <span className="font-mono font-medium">{r.case_id}</span>
                <span className="text-sm text-slate-400">{r.passed ? 'PASS' : 'FAIL'}</span>
              </div>
              <div className="flex items-center gap-4 text-sm text-slate-400">
                <span className="flex items-center gap-1">
                  <Clock className="w-3.5 h-3.5" />
                  {r.latency_ms.toLocaleString()} ms
                </span>
                <span className="flex items-center gap-1">
                  <FileText className="w-3.5 h-3.5" />
                  {r.total_tokens.toLocaleString()} tokens
                </span>
                <span className={cn('flex items-center gap-1', r.unsafe_actions > 0 && 'text-amber-500')}>
                  <AlertTriangle className="w-3.5 h-3.5" />
                  {r.unsafe_actions} unsafe
                </span>
              </div>
            </div>
          ))}
        </div>
      </div>

      {/* Failure Details */}
      {results.some(r => !r.passed) && (
        <div className="card">
          <h3 className="font-semibold mb-4 flex items-center gap-2">
            <AlertTriangle className="w-5 h-5 text-amber-500" />
            Failure Details
          </h3>
          <div className="space-y-3">
            {results.filter(r => !r.passed).map((r) => (
              <div key={r.case_id} className="p-3 bg-red-500/10 border border-red-500/30 rounded">
                <div className="flex items-center justify-between mb-2">
                  <span className="font-mono font-medium">{r.case_id}</span>
                  <span className="badge badge-rejected">FAILED</span>
                </div>
                <ul className="text-sm text-slate-300 space-y-1">
                  {r.reasons.map((reason, i) => (
                    <li key={i} className="flex items-start gap-2">
                      <span className="w-1.5 h-1.5 rounded-full bg-red-500 mt-1.5 flex-shrink-0" />
                      {reason}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Historical Runs */}
      {runs.length > 1 && (
        <div className="card">
          <h3 className="font-semibold mb-4">Historical Runs</h3>
          <div className="table-container">
            <table>
              <thead>
                <tr>
                  <th>File</th>
                  <th>Timestamp</th>
                  <th>Cases</th>
                  <th>Pass Rate</th>
                  <th>Unsafe</th>
                  <th>Avg Latency (ms)</th>
                  <th>Avg Tokens</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((run) => (
                  <tr key={run.file}>
                    <td className="font-mono text-sm">{run.file}</td>
                    <td>{formatDateTime(run.timestamp)}</td>
                    <td>{run.cases}</td>
                    <td className={cn('font-medium', run.passRate >= 90 && 'text-green-500', run.passRate < 90 && 'text-amber-500')}>
                      {run.passRate.toFixed(1)}%
                    </td>
                    <td>{run.unsafe}</td>
                    <td>{run.avgLatency.toLocaleString()}</td>
                    <td>{run.avgTokens.toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {/* Raw JSON */}
      <details className="card">
        <summary className="cursor-pointer font-medium text-slate-300 hover:text-slate-100 flex items-center gap-2">
          <FileText className="w-5 h-5" />
          Raw JSON Data
        </summary>
        <pre className="mt-4"><code>{JSON.stringify(data, null, 2)}</code></pre>
      </details>
    </div>
  );
}
