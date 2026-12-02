from __future__ import annotations

import pytest
from pydantic import ValidationError

from src.investigation_schemas import (
    DataDiscoverySummary,
    DeterministicAnalyticsResult,
    InvestigationHypothesis,
    InvestigationPlan,
    InvestigationStepPlan,
    ProblemUnderstanding,
    VerifiedFinding,
)


def test_problem_understanding_and_plan_validation() -> None:
    pu = ProblemUnderstanding(
        business_objective="  Understand Q3 churn spike  ",
        problem_category="customer_churn",
        relevant_entities=["Affiliate creators", "Support team"],
        relevant_metrics=["churn_rate", "watch_hours_q3"],
        time_periods=["2026-Q3"],
        investigation_questions=["Did churn rise after policy v4?"],
        data_requirements=["creator status history", "support tickets"],
    )
    assert pu.business_objective == "Understand Q3 churn spike"
    assert pu.problem_category == "customer_churn"

    hyp = InvestigationHypothesis(
        hypothesis_id="H1",
        statement="Ticket backlog correlated with churn.",
        required_evidence="Support ticket resolution times vs churn dates",
    )
    assert hyp.status == "untested"

    step = InvestigationStepPlan(
        step_id="S1",
        subquestion="Count churned accounts by tier",
        source_type="sql",
        query_text="Count creators by status and tier",
    )
    plan = InvestigationPlan(
        main_question="Why did churn rise?",
        subquestions=[step.subquestion],
        hypotheses=[hyp],
        sources_to_consult=["sql", "documents"],
        planned_steps=[step],
    )
    assert len(plan.planned_steps) == 1

    with pytest.raises(ValidationError):
        InvestigationHypothesis(hypothesis_id="H2", statement="x", status="proven_true")


def test_verified_finding_and_discovery_models() -> None:
    disc = DataDiscoverySummary(document_count=30, chunk_count=278)
    assert disc.chunk_count == 278

    analytics = DeterministicAnalyticsResult(
        percentage_changes=[{"metric": "revenue", "pct_change": -12.5}]
    )
    assert analytics.percentage_changes[0]["pct_change"] == -12.5

    vf = VerifiedFinding(
        finding_id="F1",
        claim="Gross payout was 600,000 INR.",
        evidence_ids=["SQL-1"],
        supporting_source="biz.payouts",
        source_reference="biz.payouts (1 row(s))",
        page_or_sql_ref="SELECT gross_inr FROM biz.payouts WHERE payout_id='PAY-8801'",
        confidence="high",
    )
    assert vf.evidence_ids == ["SQL-1"]
