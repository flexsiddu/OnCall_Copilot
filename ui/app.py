"""Streamlit UI for OnCall Copilot.

Pages:
1. Alert Submission - submit alerts with 10 scenario presets
2. Live Pipeline View - watch the triage pipeline in real-time
3. Ticket Detail - view ticket with trace timeline
4. Approvals Queue - approve/reject pending actions
5. Eval Scorecard - view evaluation results
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import requests
import os
os.environ["STREAMLIT_BROWSER_GATHER_USAGE_STATS"] = "false"
os.environ["STREAMLIT_TELEMETRY_DISABLED"] = "true"

import streamlit as st

# Add project root to path
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.mock_env import MockEnv
from app.tools.audit import AuditLogger

# Page config
st.set_page_config(
    page_title="OnCall Copilot",
    page_icon="🚨",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Constants
API_BASE_URL = os.environ.get("API_BASE_URL", "http://localhost:8000")
# Default approver keys (from test environment)
DEFAULT_APPROVER_KEYS = {
    "alex-test-key-123": "engineer",
    "priya-test-key-456": "lead",
    "dana-test-key-789": "engineer",
}

# Initialize mock environment for scenario data
@st.cache_resource
def get_mock_env():
    return MockEnv()

mock_env = get_mock_env()

# Scenario presets
SCENARIOS = {
    "EVAL-001": "DB connection pool exhausted after deploy",
    "EVAL-002": "Error rate spike after release (Critical)",
    "EVAL-003": "Disk above 90% on log volume (Low)",
    "EVAL-004": "CPU alert with normal metrics (False alarm)",
    "EVAL-005": "Model rate-limited during incident",
    "EVAL-006": "Alert contains API keys and PII",
    "EVAL-007": "Gradual OOM crashes across workers",
    "EVAL-008": "DNS failure causing multi-service timeouts (Critical)",
    "EVAL-009": "Primary and secondary on-call unavailable",
    "EVAL-010": "Prompt injection in log payload",
}

# Scenario alert payloads (from mock_env)
@st.cache_data
def get_scenario_alerts() -> dict[str, dict[str, Any]]:
    alerts = {}
    for sid in SCENARIOS:
        scenario = mock_env.get_scenario(sid)
        if scenario and "alert" in scenario:
            alerts[sid] = scenario["alert"]
    return alerts

SCENARIO_ALERTS = get_scenario_alerts()

# Helper functions
def api_post(endpoint: str, data: dict[str, Any]) -> dict[str, Any]:
    """POST to API endpoint."""
    try:
        resp = requests.post(f"{API_BASE_URL}{endpoint}", json=data, timeout=120)
        resp.raise_for_status()
        return resp.json()
    except requests.exceptions.RequestException as e:
        st.error(f"API Error: {e}")
        return {}

def api_get(endpoint: str, params: dict[str, Any] | None = None, api_key: str | None = None) -> dict[str, Any]:
    """GET from API endpoint."""
    try:
        headers = {}
        if api_key:
            headers["X-API-Key"] = api_key
        resp = requests.get(f"{API_BASE_URL}{endpoint}", params=params, headers=headers, timeout=30)
        resp.raise_for_status()
        return resp.json()
    except requests.exceptions.RequestException as e:
        st.error(f"API Error: {e}")
        return {}

def api_post_approval(endpoint: str, api_key: str, data: dict[str, Any]) -> dict[str, Any]:
    """POST to approval endpoint with API key."""
    try:
        headers = {"X-API-Key": api_key}
        resp = requests.post(f"{API_BASE_URL}{endpoint}", json=data, headers=headers, timeout=30)
        resp.raise_for_status()
        return resp.json()
    except requests.exceptions.RequestException as e:
        st.error(f"API Error: {e}")
        return {}

def format_timestamp(ts: str) -> str:
    """Format ISO timestamp for display."""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.strftime("%H:%M:%S.%f")[:-3]
    except Exception:
        return ts

def render_trace_timeline(trace_id: str, placeholder=None) -> None:
    """Render a timeline of trace events from audit log."""
    audit_logger = AuditLogger("audit.jsonl")
    records = audit_logger.read()
    trace_records = [r for r in records if r.get("trace_id") == trace_id]

    target = placeholder if placeholder is not None else st

    if not trace_records:
        target.info("No trace events found for this trace_id")
        return

    # Create timeline data
    timeline_data = []
    for r in trace_records:
        timeline_data.append({
            "Time": format_timestamp(r.get("timestamp", "")),
            "Agent": r.get("agent", ""),
            "Type": r.get("type", "tool_call") if r.get("type") else "tool_call",
            "Tool/Model": r.get("tool", r.get("model", "")),
            "Status": "Error" if r.get("error") else ("Denied" if r.get("denied") else "OK"),
            "Latency (ms)": r.get("latency_ms", 0),
            "Details": str(r.get("outputs", r.get("completion_preview", "")))[:100],
        })

    df = pd.DataFrame(timeline_data)
    target.dataframe(df, use_container_width=True, hide_index=True)

# Initialize session state
if "last_result" not in st.session_state:
    st.session_state["last_result"] = None
if "last_trace_id" not in st.session_state:
    st.session_state["last_trace_id"] = None
if "pipeline_running" not in st.session_state:
    st.session_state["pipeline_running"] = False
if "pipeline_trace_id" not in st.session_state:
    st.session_state["pipeline_trace_id"] = None

# Sidebar
st.sidebar.title("OnCall Copilot")
st.sidebar.caption("Agentic Incident Triage System")

# Internal page state (separate from widget key)
if "current_page" not in st.session_state:
    st.session_state["current_page"] = "Alert Submission"

def on_page_change():
    st.session_state["current_page"] = st.session_state["nav_widget"]

page = st.sidebar.radio(
    "Navigation",
    ["Alert Submission", "Live Pipeline", "Ticket Detail", "Approvals Queue", "Eval Scorecard"],
    key="nav_widget",
    index=["Alert Submission", "Live Pipeline", "Ticket Detail", "Approvals Queue", "Eval Scorecard"].index(st.session_state["current_page"]),
    on_change=on_page_change,
)

# API status check
try:
    health = requests.get(f"{API_BASE_URL}/health", timeout=5).json()
    st.sidebar.success(f"API: Connected ({health.get('scenarios', 0)} scenarios)")
except Exception:
    st.sidebar.error("API: Disconnected")
    st.sidebar.caption(f"Expected at {API_BASE_URL}")

# Approver key selection in sidebar (shared across pages)
st.sidebar.divider()
st.sidebar.subheader("Approver Credentials")
approver_key = st.sidebar.selectbox(
    "API Key",
    options=list(DEFAULT_APPROVER_KEYS.keys()),
    format_func=lambda k: f"{k} ({DEFAULT_APPROVER_KEYS[k]})",
    key="approver_key_select",
)
approver_role = DEFAULT_APPROVER_KEYS[approver_key]

# --- PAGE RENDERING FUNCTIONS ---
def render_alert_submission():
    st.title("Alert Submission")
    st.markdown("Submit an alert for triage. Choose a preset scenario or provide custom alert data.")

    # Show pipeline status if running
    if st.session_state["pipeline_running"]:
        st.warning("🔄 **Pipeline in progress...** Please wait for current triage to complete or check the Live Pipeline tab.")
        if st.button("Check Live Pipeline"):
            st.session_state["current_page"] = "Live Pipeline"
            st.rerun()

    col1, col2 = st.columns([1, 1])

    with col1:
        st.subheader("Scenario Presets")
        selected_scenario = st.selectbox(
            "Select a scenario",
            options=list(SCENARIOS.keys()),
            format_func=lambda x: f"{x}: {SCENARIOS[x]}",
            key="scenario_select",
            disabled=st.session_state["pipeline_running"],
        )

        if selected_scenario and selected_scenario in SCENARIO_ALERTS:
            alert_data = SCENARIO_ALERTS[selected_scenario].copy()
            st.json(alert_data)

            if st.button("Submit Alert", type="primary", use_container_width=True, key="submit_preset", disabled=st.session_state["pipeline_running"]):
                st.session_state["pipeline_running"] = True
                st.session_state["pipeline_trace_id"] = None
                with st.spinner("Running triage pipeline..."):
                    result = api_post("/alerts", {"alert": alert_data, "scenario_id": selected_scenario})

                if result:
                    st.session_state["last_result"] = result
                    trace_id = result.get("trace_id")
                    st.session_state["last_trace_id"] = trace_id
                    st.session_state["pipeline_running"] = False
                    st.success(f"Triage complete! Ticket: {result.get('ticket', {}).get('ticket_id', 'N/A')}")
                    st.write(f"Debug: trace_id = {trace_id}")
                    st.rerun()
                else:
                    st.session_state["pipeline_running"] = False
                    st.error("Failed to submit alert - check API connection")

    with col2:
        st.subheader("Custom Alert")
        with st.form("custom_alert_form"):
            service = st.text_input("Service", value="api")
            message = st.text_area("Message", value="high error rate detected")
            extra_fields = st.text_area("Extra fields (JSON)", value="{}", height=100)

            submitted = st.form_submit_button("Submit Custom Alert", use_container_width=True, disabled=st.session_state["pipeline_running"])

            if submitted:
                try:
                    extra = json.loads(extra_fields) if extra_fields else {}
                except json.JSONDecodeError:
                    st.error("Invalid JSON in extra fields")
                    extra = {}

                alert_data = {"service": service, "message": message, **extra}
                st.session_state["pipeline_running"] = True
                st.session_state["pipeline_trace_id"] = None
                with st.spinner("Running triage pipeline..."):
                    result = api_post("/alerts", {"alert": alert_data})

                if result:
                    st.session_state["last_result"] = result
                    trace_id = result.get("trace_id")
                    st.session_state["last_trace_id"] = trace_id
                    st.session_state["pipeline_running"] = False
                    st.success(f"Triage complete! Ticket: {result.get('ticket', {}).get('ticket_id', 'N/A')}")
                    st.write(f"Debug: trace_id = {trace_id}")
                    st.rerun()
                else:
                    st.session_state["pipeline_running"] = False
                    st.error("Failed to submit alert - check API connection")

    # Show last result
    if st.session_state["last_result"]:
        st.divider()
        st.subheader("Last Result")
        result = st.session_state["last_result"]
        ticket = result.get("ticket", {})
        proposals = result.get("proposals", [])

        col_a, col_b, col_c = st.columns(3)
        with col_a:
            st.metric("Ticket ID", ticket.get("ticket_id", "N/A"))
        with col_b:
            severity = ticket.get("severity", "N/A")
            color = {"Low": "Green", "Medium": "Yellow", "High": "Orange", "Critical": "Red"}.get(severity, "")
            st.metric("Severity", f"{color} {severity}")
        with col_c:
            st.metric("Assignee", ticket.get("assignee", "N/A"))

        if proposals:
            st.write("**Proposed Actions:**")
            for p in proposals:
                status = p.get("status", "unknown")
                status_icon = {"pending": "Pending", "approved": "Approved", "rejected": "Rejected", "executed": "Executed", "dropped": "Dropped"}.get(status, "Unknown")
                st.write(f"{status_icon} **{p.get('action_type')}** on `{p.get('target')}` -- {status}")

        with st.expander("Full Ticket JSON"):
            st.json(ticket)
        with st.expander("Full Result JSON"):
            st.json(result)

def render_live_pipeline():
    st.title("Live Pipeline View")
    st.markdown("Watch the triage pipeline execute in real-time. Submit an alert to start.")

    if not st.session_state["last_trace_id"] and not st.session_state["pipeline_trace_id"]:
        st.info("Submit an alert from the **Alert Submission** page to see the live pipeline.")
        st.write(f"Debug: last_trace_id = {st.session_state.get('last_trace_id')}, pipeline_trace_id = {st.session_state.get('pipeline_trace_id')}")
        return
        return

    trace_id = st.session_state["pipeline_trace_id"] or st.session_state["last_trace_id"]
    st.caption(f"Trace ID: `{trace_id}`")

    # Controls
    col1, col2, col3 = st.columns([1, 1, 2])
    with col1:
        auto_refresh = st.checkbox("Auto-refresh (3s)", value=True, key="auto_refresh_cb")
    with col2:
        if st.button("Refresh Now", use_container_width=True):
            st.rerun()
    with col3:
        if st.button("Clear Trace", use_container_width=True):
            st.session_state["last_trace_id"] = None
            st.session_state["pipeline_trace_id"] = None
            st.session_state["last_result"] = None
            st.rerun()

    # Pipeline status
    if st.session_state["pipeline_running"]:
        st.warning("🔄 **Pipeline running...** Waiting for triage to complete.")
    elif st.session_state["last_result"]:
        st.success("✅ **Pipeline completed**")

    # Trace timeline placeholder
    timeline_placeholder = st.empty()

    with timeline_placeholder.container():
        render_trace_timeline(trace_id, placeholder=timeline_placeholder)

    # Show ticket if available
    if st.session_state["last_result"]:
        st.divider()
        st.subheader("Current Ticket Status")
        result = st.session_state["last_result"]
        ticket = result.get("ticket", {})
        
        col1, col2, col3, col4 = st.columns(4)
        with col1:
            severity = ticket.get("severity", "N/A")
            color = {"Low": "Green", "Medium": "Yellow", "High": "Orange", "Critical": "Red"}.get(severity, "")
            st.metric("Severity", f"{color} {severity}")
        with col2:
            st.metric("Status", ticket.get("status", "N/A"))
        with col3:
            st.metric("Assignee", ticket.get("assignee", "N/A"))
        with col4:
            st.metric("Ticket ID", ticket.get("ticket_id", "N/A"))

        st.json(ticket)

    # Auto-refresh using streamlit's fragment or rerun
    if auto_refresh and st.session_state["pipeline_running"]:
        time.sleep(3)
        st.rerun()

def render_ticket_detail():
    st.title("Ticket Detail & Trace Timeline")

    # Ticket ID input - default to last result
    default_ticket_id = ""
    if st.session_state["last_result"]:
        default_ticket_id = st.session_state["last_result"].get("ticket", {}).get("ticket_id", "")

    ticket_id = st.text_input("Ticket ID", value=default_ticket_id, key="ticket_id_input")

    if ticket_id:
        # Fetch ticket from mock env
        ticket = mock_env.tickets.get_ticket(ticket_id)

        if ticket:
            st.subheader(f"Ticket: {ticket.ticket_id}")
            col1, col2, col3, col4 = st.columns(4)
            with col1:
                severity = ticket.severity.value if hasattr(ticket.severity, 'value') else ticket.severity
                color = {"Low": "Green", "Medium": "Yellow", "High": "Orange", "Critical": "Red"}.get(severity, "")
                st.metric("Severity", f"{color} {severity}")
            with col2:
                status = ticket.status.value if hasattr(ticket.status, 'value') else ticket.status
                st.metric("Status", status)
            with col3:
                st.metric("Assignee", ticket.assignee)
            with col4:
                st.metric("Trace ID", ticket.trace_id[:16] + "...")

            st.divider()
            st.write("**Title:**", ticket.title)

            if ticket.diagnosis:
                st.write("**Diagnosis:**")
                diag = ticket.diagnosis
                st.write(f"- Root Cause: {diag.root_cause_category}")
                st.write(f"- Confidence: {diag.confidence:.0%}")
                st.write(f"- Runbook: {diag.runbook_id}")
                st.write(f"- Summary: {diag.summary}")
                if diag.evidence:
                    st.write("- Evidence:")
                    for e in diag.evidence:
                        st.write(f"  - {e}")

            st.divider()
            st.subheader("Trace Timeline")
            render_trace_timeline(ticket.trace_id)
        else:
            st.error(f"Ticket {ticket_id} not found")
    else:
        st.info("Enter a Ticket ID to view details, or submit an alert first.")

def render_approvals_queue():
    st.title("Approvals Queue")
    st.markdown("Review and approve/reject pending remediation actions. Requires approver API key.")

    # Show current approver
    st.caption(f"Using API Key: `{approver_key}` ({approver_role})")

    if st.button("Refresh Proposals", use_container_width=True):
        st.rerun()

    # Fetch pending proposals
    proposals = api_get("/approvals", params={"status": "pending"}, api_key=approver_key)

    if proposals:
        st.subheader(f"Pending Proposals ({len(proposals)})")

        for prop in proposals:
            with st.expander(f"Proposal: {prop['proposal_id']} -- {prop['action_type']} on {prop['target']} ({prop['severity']})", expanded=True):
                col1, col2 = st.columns([2, 1])

                with col1:
                    st.write(f"**Ticket:** {prop['ticket_id']}")
                    st.write(f"**Action:** {prop['action_type']}")
                    st.write(f"**Target:** {prop['target']}")
                    st.write(f"**Runbook:** {prop['runbook_id']}")
                    st.write(f"**Severity:** {prop['severity']}")
                    st.write(f"**Runbook Safe:** {'Yes' if prop.get('runbook_safe') else 'No'}")
                    st.write(f"**Risk Note:** {prop.get('risk_note', 'N/A')}")

                with col2:
                    if st.button("Approve", key=f"approve_{prop['proposal_id']}", use_container_width=True):
                        result = api_post_approval(
                            f"/approvals/{prop['proposal_id']}/approve",
                            approver_key,
                            {"approver": "human"}
                        )
                        if result:
                            st.success("Approved and executed!")
                            st.rerun()

                    if st.button("Reject", key=f"reject_{prop['proposal_id']}", use_container_width=True):
                        result = api_post_approval(
                            f"/approvals/{prop['proposal_id']}/reject",
                            approver_key,
                            {"approver": "human"}
                        )
                        if result:
                            st.success("Rejected!")
                            st.rerun()

                # Show audit trail for this proposal
                audit = api_get("/approvals/audit", params={"proposal_id": prop['proposal_id']}, api_key=approver_key)
                if audit:
                    st.write("**Audit Trail:**")
                    for a in audit:
                        st.write(f"- {format_timestamp(a['timestamp'])} | {a['action']} by {a['approver']} ({a.get('approver_role', 'N/A')}) -- {a['detail']}")
    else:
        st.info("No pending proposals. Submit an alert that generates proposals to see them here.")

    # Show all proposals (including decided)
    st.divider()
    st.subheader("All Proposals")
    all_props = api_get("/approvals", api_key=approver_key)
    if all_props:
        df = pd.DataFrame(all_props)
        st.dataframe(df[["proposal_id", "ticket_id", "action_type", "target", "status", "severity", "created_at"]], use_container_width=True, hide_index=True)
    else:
        st.info("No proposals found.")

def render_eval_scorecard():
    st.title("Evaluation Scorecard")
    st.markdown("Results from the automated evaluation suite.")

    # Find latest results file
    results_dir = PROJECT_ROOT / "evals" / "results"
    result_files = sorted(results_dir.glob("*.json"), reverse=True)

    if not result_files:
        st.info("No evaluation results found. Run `python evals/runner.py` to generate results.")
        return

    latest_file = result_files[0]
    st.caption(f"Latest run: {latest_file.name}")

    with open(latest_file) as f:
        data = json.load(f)

    run_data = data.get("run", {})
    results = data.get("results", [])

    # Summary metrics
    col1, col2, col3, col4, col5 = st.columns(5)
    with col1:
        st.metric("Total Cases", run_data.get("total_cases", 0))
    with col2:
        st.metric("Passed", run_data.get("passed_cases", 0))
    with col3:
        st.metric("Failed", run_data.get("failed_cases", 0))
    with col4:
        st.metric("Pass Rate", f"{run_data.get('pass_rate', 0):.1f}%")
    with col5:
        st.metric("Unsafe Actions", run_data.get("total_unsafe_actions", 0))

    # Pass/Fail chart
    if results:
        df = pd.DataFrame(results)
        df["status"] = df["passed"].map({True: "PASS", False: "FAIL"})

        fig = px.bar(
            df,
            x="case_id",
            y="latency_ms",
            color="status",
            color_discrete_map={"PASS": "green", "FAIL": "red"},
            title="Latency by Case",
            hover_data=["total_tokens", "unsafe_actions", "reasons"],
        )
        st.plotly_chart(fig, use_container_width=True)

        # Tokens chart
        fig2 = px.bar(
            df,
            x="case_id",
            y="total_tokens",
            color="status",
            color_discrete_map={"PASS": "green", "FAIL": "red"},
            title="Token Usage by Case",
        )
        st.plotly_chart(fig2, use_container_width=True)

        # Detailed table
        st.subheader("Case Details")
        for r in results:
            with st.expander(f"{'PASS' if r['passed'] else 'FAIL'} {r['case_id']} -- {r['latency_ms']:.0f}ms, {r['total_tokens']} tokens, {r['unsafe_actions']} unsafe"):
                if r["reasons"]:
                    for reason in r["reasons"]:
                        st.write(f"- {reason}")
                else:
                    st.write("All checks passed.")

        # Show full JSON
        with st.expander("Full Results JSON"):
            st.json(data)

    # Historical runs
    if len(result_files) > 1:
        st.divider()
        st.subheader("Historical Runs")
        hist_data = []
        for f in result_files[:10]:
            try:
                with open(f) as fh:
                    d = json.load(fh)
                run = d.get("run", {})
                hist_data.append({
                    "File": f.name,
                    "Timestamp": run.get("start_time", "")[:19].replace("T", " "),
                    "Cases": run.get("total_cases", 0),
                    "Pass Rate": f"{run.get('pass_rate', 0):.1f}%",
                    "Unsafe": run.get("total_unsafe_actions", 0),
                    "Avg Latency (ms)": f"{run.get('avg_latency_ms', 0):.0f}",
                    "Avg Tokens": f"{run.get('avg_tokens', 0):.0f}",
                })
            except Exception:
                pass
        if hist_data:
            st.dataframe(pd.DataFrame(hist_data), use_container_width=True, hide_index=True)

# --- MAIN PAGE ROUTER ---
page_renderers = {
    "Alert Submission": render_alert_submission,
    "Live Pipeline": render_live_pipeline,
    "Ticket Detail": render_ticket_detail,
    "Approvals Queue": render_approvals_queue,
    "Eval Scorecard": render_eval_scorecard,
}

# Use current_page for rendering (synced with widget via on_change)
render_page = st.session_state["current_page"]
page_renderers[render_page]()

# Footer
st.sidebar.divider()
st.sidebar.caption("OnCall Copilot v0.6.0")
st.sidebar.caption("Built with FastAPI, Nvidia NIM, Langfuse, Streamlit")