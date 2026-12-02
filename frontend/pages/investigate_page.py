from __future__ import annotations

import threading
from typing import Any

import streamlit as st

from frontend.components.execution_tracker import render_execution_view
from frontend.components.results_view import render_results_workspace
from frontend.components.source_cards import render_source_selector
from frontend.pages.helpers import get_store_or_error
from frontend.state import record_investigation_run
from src.config import Settings
from src.investigation_graph import run_business_investigation

_EXAMPLE_PROMPTS: tuple[tuple[str, str], ...] = (
    (
        "DMCA & Suspensions",
        "Investigate whether creator suspensions and copyright enforcement actions affected streaming reliability, monetization and payouts.",
    ),
    (
        "Cloud Security & ACLs",
        "Investigate any cloud storage bucket ACL misconfigurations, unauthorized external data access, and related security incidents across MWI infrastructure.",
    ),
    (
        "Financial Reconciliation",
        "Reconcile Q4 ledger transactions against payment gateway settlements including PG_ERR_4092 chargebacks, creator platform fees, and agency commissions.",
    ),
    (
        "Infra & RTMP Stability",
        "Investigate November streaming ingest disconnections, transcoder errors, playback impact, and production rollout status across ingest nodes.",
    ),
    (
        "Fraud & Overrides",
        "Identify potentially coordinated creator activity, suspicious virtual gifting patterns, payout manipulation, and abuse of internal fraud overrides.",
    ),
)


def _set_example_prompt(idx: int, text: str) -> None:
    st.session_state["m5_problem_input"] = text
    st.session_state["active_preset_idx"] = idx
    st.session_state["active_preset_text"] = text


def _finalize_job_if_done(job: dict[str, Any] | None) -> bool:
    """Persist completed/failed background investigation state cleanly and return True when done."""
    if not job:
        return False
    with job["lock"]:
        done = bool(job.get("done"))
        result = job.get("result")
        error = job.get("error")
    if not done:
        return False

    st.session_state["active_investigation_job"] = None
    if error:
        st.session_state["inv_last_error"] = error
    elif result is not None:
        st.session_state["inv_last_error"] = None
        st.session_state["latest_investigation"] = result
        st.session_state["show_gap_closure_plan"] = False
        record_investigation_run(result)
    return True


def _start_background_investigation(
    problem: str,
    settings: Settings,
    max_iter: int,
    backoff_sleep: bool,
    selected_sources: list[str] | None,
) -> dict[str, Any]:
    """Launch investigation in a background thread so Streamlit widget reruns never abort it."""
    store = get_store_or_error(show_ui_error=False)
    runner_fn = run_business_investigation
    job: dict[str, Any] = {
        "lock": threading.Lock(),
        "thread": None,
        "active_node": "understand_problem",
        "state": {"problem": problem},
        "result": None,
        "error": None,
        "done": False,
        "problem": problem,
    }

    def _worker() -> None:
        def _on_progress(node_name: str, merged_state: dict[str, Any]) -> None:
            with job["lock"]:
                job["active_node"] = node_name
                job["state"] = dict(merged_state)

        try:
            res = runner_fn(
                problem,
                settings,
                vector_store=store,
                max_iterations=int(max_iter),
                enable_rate_limit_sleep=bool(backoff_sleep),
                enabled_sources=selected_sources,
                progress_callback=_on_progress,
            )
            with job["lock"]:
                job["result"] = res
                job["state"] = dict(res)
                job["active_node"] = None
                job["done"] = True
        except Exception as exc:
            with job["lock"]:
                job["error"] = str(exc)
                job["active_node"] = None
                job["done"] = True

    thread = threading.Thread(target=_worker, daemon=True, name="mwi-investigation-worker")
    job["thread"] = thread
    st.session_state["latest_investigation"] = None
    st.session_state["inv_last_error"] = None
    st.session_state["selected_citation_key"] = None
    st.session_state["show_gap_closure_plan"] = False
    st.session_state["active_investigation_job"] = job
    thread.start()
    thread.join(timeout=0.35)
    return job


@st.fragment(run_every=0.8)
def _render_live_job_monitor() -> None:
    """Poll active background investigation cleanly; clicking any UI button does not stop the worker."""
    job = st.session_state.get("active_investigation_job")
    if not job:
        return
    if _finalize_job_if_done(job):
        st.rerun(scope="app")
        return

    with job["lock"]:
        active_node = job.get("active_node")
        snap_state = dict(job.get("state") or {})

    with st.status(
        "Running multi-source investigation in background — switching views or opening expanders will not stop it...",
        expanded=True,
    ):
        render_execution_view(snap_state, active_node=active_node, expanded=True)


def _telemetry_header_summary(inv_state: dict[str, Any]) -> str:
    """Build exact one-line telemetry summary strictly from backend source_execution counts."""
    source_exec = inv_state.get("source_execution", [])
    if not source_exec:
        return "Execution Stage & Source Telemetry"
    queried = sum(1 for s in source_exec if getattr(s, "executed", False))
    with_ev = sum(1 for s in source_exec if getattr(s, "result_count", 0) > 0)
    empty_or_fail = max(0, queried - with_ev)
    return (
        f"Execution Stage & Source Telemetry — "
        f"{queried} sources queried · {with_ev} returned evidence · {empty_or_fail} returned nothing"
    )


def render_investigate_page(settings: Settings, sys_status: dict[str, Any]) -> None:
    """Render Primary Workspace: compact prompt, sticky CTA, preset chips, 5 source cards, live status, results."""
    active_job = st.session_state.get("active_investigation_job")
    if active_job is not None:
        _finalize_job_if_done(active_job)
        active_job = st.session_state.get("active_investigation_job")
    is_running = active_job is not None

    max_iter = int(st.session_state.get("inv_max_iter", 5))
    backoff_sleep = bool(st.session_state.get("inv_rate_sleep", True))

    st.markdown('<div class="mwi-hero-title">What would you like to investigate?</div>', unsafe_allow_html=True)
    st.markdown(
        '<div class="mwi-hero-sub">Investigate complex business problems across connected enterprise data sources.</div>',
        unsafe_allow_html=True,
    )

    # Compact ~3-row business question textarea
    problem_text = st.text_area(
        "Business Problem Statement",
        placeholder="Describe the incident, operational anomaly, policy concern, or financial discrepancy to investigate...",
        height=78,
        disabled=is_running,
        key="m5_problem_input",
        label_visibility="collapsed",
    )
    clean_problem = problem_text.strip()

    # Clear active preset state automatically if the user edited the query manually
    if clean_problem != str(st.session_state.get("active_preset_text") or "").strip():
        st.session_state["active_preset_idx"] = None
        st.session_state["active_preset_text"] = ""

    # Compute current source selection cleanly from session state so CTA renders directly below query box
    auto_mode = st.session_state.get("inv_source_mode", "Auto-select all available sources") == "Auto-select all available sources"
    sources_info = sys_status["sources"]
    checks = st.session_state.get("inv_source_checks", {})
    pre_selected = (
        None
        if auto_mode
        else [k for k in ("documents", "sql", "logs", "emails", "slack") if sources_info[k]["available"] and checks.get(k, True)]
    )
    no_sources_enabled = pre_selected is not None and len(pre_selected) == 0

    # Primary CTA directly under the query box + sticky at bottom of Investigate viewport
    start_label = "Investigation Running..." if is_running else "Start Investigation"
    st.markdown('<span class="mwi-sticky-cta-marker"></span>', unsafe_allow_html=True)
    start_clicked = st.button(
        start_label,
        type="primary",
        icon=":material/hourglass_top:" if is_running else ":material/play_arrow:",
        disabled=is_running or (not clean_problem) or no_sources_enabled,
        width="stretch",
        key="start_investigation_btn",
    )

    if not clean_problem:
        st.caption(f"{len(clean_problem)} character(s) · Enter a question or choose an example below to begin.")
    elif no_sources_enabled:
        st.warning("At least one available source must be enabled in Manual source selection mode.")

    # Example preset chips with clear active/selected visual highlight
    active_idx = st.session_state.get("active_preset_idx")
    chip_cols = st.columns(len(_EXAMPLE_PROMPTS))
    for idx, (label, prompt_text) in enumerate(_EXAMPLE_PROMPTS):
        is_active = active_idx == idx
        with chip_cols[idx]:
            st.button(
                f"✓ {label}" if is_active else label,
                key=f"preset_btn_{idx}",
                type="primary" if is_active else "secondary",
                width="stretch",
                disabled=is_running,
                on_click=_set_example_prompt,
                args=(idx, prompt_text),
                help=prompt_text,
            )

    # Interactive 5-source selection cards in one place
    st.markdown("**Select Data Sources**")
    selected_sources = render_source_selector(sys_status, disabled=is_running)

    if start_clicked and clean_problem and not is_running:
        launched_job = _start_background_investigation(
            clean_problem,
            settings,
            max_iter,
            backoff_sleep,
            selected_sources,
        )
        _finalize_job_if_done(launched_job)
        active_job = st.session_state.get("active_investigation_job")
        if active_job is not None:
            st.rerun()

    if st.session_state.get("active_investigation_job") is not None:
        _render_live_job_monitor()

    if st.session_state.get("inv_last_error"):
        st.error(f"Investigation failed before completion: {st.session_state['inv_last_error']}")

    inv_state = st.session_state.get("latest_investigation")
    if inv_state and st.session_state.get("active_investigation_job") is None:
        with st.expander(_telemetry_header_summary(inv_state), icon=":material/monitoring:", expanded=False):
            render_execution_view(inv_state, expanded=True)

        def _rerun_unresolved(followup_prompt: str) -> None:
            st.session_state["m5_problem_input"] = followup_prompt
            job = _start_background_investigation(
                followup_prompt,
                settings,
                max_iter,
                backoff_sleep,
                selected_sources,
            )
            _finalize_job_if_done(job)
            st.rerun()

        render_results_workspace(inv_state, on_rerun_unresolved=_rerun_unresolved)
