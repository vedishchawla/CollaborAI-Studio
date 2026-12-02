"""Tests for the Hallucination & Output Verification Guard Agent (`HallucinationGuardAgent`)."""

import pytest
from typing import Optional, Type, TypeVar
from pydantic import BaseModel

from app.agents.registry import agent_registry
from app.llm.mock_provider import MockLLMProvider
from app.orchestration.state_graph import CoordinationStateGraph
from app.schemas.agent_io import FindingsVerificationOutput, FindingAuditItem
from app.schemas.state import (
    Assertion,
    Constraint,
    Finding,
    SharedState,
    SpecialistProfile,
)

T = TypeVar("T", bound=BaseModel)


class _HallucinationCatchingMockLLM(MockLLMProvider):
    """Mock LLM subclass that flags finding FND-FIN-001 as hallucinated with a grounded correction."""

    async def generate_structured(
        self,
        prompt: str,
        response_model: Type[T],
        system_instruction: Optional[str] = None,
        temperature: float = 0.2,
    ) -> T:
        if response_model == FindingsVerificationOutput:
            return FindingsVerificationOutput(
                audits=[
                    FindingAuditItem(
                        finding_id="FND-FIN-001",
                        agent_name="FinancialModelingAgent",
                        hallucination_detected=True,
                        grounding_score=0.55,
                        mcp_evidence_aligned=False,
                        goal_aligned=True,
                        issues_found=["Claimed $999M budget contradicts extracted $100K cap."],
                        corrected_claim="Grounded claim matching $100K budget",
                        rationale="Rewrote claim to match retrieved calculator and constraint baseline.",
                    )
                ],
                overall_grounding_score=0.55,
                summary="Detected and auto-corrected hallucinated budget assertion.",
            )  # type: ignore
        return await super().generate_structured(prompt, response_model, system_instruction, temperature)


class TestHallucinationGuardAgent:
    def test_hallucination_guard_registered_in_registry(self):
        guard = agent_registry.get_by_name("HallucinationGuardAgent")
        assert guard is not None
        assert "Hallucination" in guard.role_title
        assert guard.is_dynamic is False

    @pytest.mark.asyncio
    async def test_verify_orchestrator_node_valid_team(self):
        graph = CoordinationStateGraph(llm_provider=MockLLMProvider(simulated_delay=0.0))
        state = SharedState(
            run_id="run-orch-valid",
            goal="Should we migrate our SaaS backend to microservices?",
        )
        events = []
        state = await graph.decompose_goal_node(state, event_callback=events.append)
        state = await graph.verify_orchestrator_node(state, event_callback=events.append)

        assert state.orchestrator_verification is not None
        assert state.orchestrator_verification.is_valid is True
        assert state.orchestrator_verification.verified_agent_count >= 1
        assert any(e.event_type == "ORCHESTRATOR_VERIFIED" for e in events)

    @pytest.mark.asyncio
    async def test_verify_orchestrator_node_auto_injects_missing_specialists(self):
        graph = CoordinationStateGraph(llm_provider=MockLLMProvider(simulated_delay=0.0))
        tech_spec = agent_registry.resolve_specialist("TechnicalArchitectureAgent")
        state = SharedState(
            run_id="run-orch-inject",
            goal="Deploy medical device firmware under a $100,000 budget with mandatory ANATEL compliance",
            constraints=[
                Constraint(constraint_id="CST-1", category="budget", description="Hard cap $100,000"),
                Constraint(constraint_id="CST-2", category="compliance", description="Mandatory ANATEL certification"),
            ],
            active_specialists=[tech_spec],
        )
        events = []
        state = await graph.verify_orchestrator_node(state, event_callback=events.append)

        assert state.orchestrator_verification is not None
        active_names = {s.agent_name for s in state.active_specialists}
        assert "FinancialModelingAgent" in active_names
        assert "RegulatoryComplianceAgent" in active_names
        assert "FinancialModelingAgent" in state.orchestrator_verification.added_missing_agents
        assert "RegulatoryComplianceAgent" in state.orchestrator_verification.added_missing_agents
        assert state.orchestrator_verification.initial_agent_count == 1
        assert state.orchestrator_verification.verified_agent_count > 1

    @pytest.mark.asyncio
    async def test_verify_orchestrator_node_deduplicates_agents(self):
        graph = CoordinationStateGraph(llm_provider=MockLLMProvider(simulated_delay=0.0))
        fin_spec = agent_registry.resolve_specialist("FinancialModelingAgent")
        mkt_spec = agent_registry.resolve_specialist("MarketResearchAgent")
        state = SharedState(
            run_id="run-orch-dedupe",
            goal="Evaluate pricing strategy",
            active_specialists=[fin_spec, fin_spec, mkt_spec],
        )
        state = await graph.verify_orchestrator_node(state)

        names = [s.agent_name for s in state.active_specialists]
        assert names.count("FinancialModelingAgent") == 1
        assert state.orchestrator_verification is not None
        assert state.orchestrator_verification.initial_agent_count == 2

    @pytest.mark.asyncio
    async def test_verify_findings_node_audits_all_findings(self):
        graph = CoordinationStateGraph(llm_provider=MockLLMProvider(simulated_delay=0.0))
        state = SharedState(
            run_id="run-fnd-audit",
            goal="Should we launch a regional delivery pilot within $100,000 budget?",
        )
        events = []
        state = await graph.decompose_goal_node(state, event_callback=events.append)
        state = await graph.verify_orchestrator_node(state, event_callback=events.append)
        state = await graph.execute_specialists_node(state, event_callback=events.append)
        state = await graph.verify_findings_node(state, event_callback=events.append)

        assert len(state.finding_verifications) == len(state.findings)
        assert all(v.verdict == "verified" for v in state.finding_verifications)
        assert all("verification" in f.evidence for f in state.findings)
        assert any(e.event_type == "FINDINGS_VERIFIED" for e in events)

    @pytest.mark.asyncio
    async def test_verify_findings_node_auto_corrects_hallucinated_claim(self):
        graph = CoordinationStateGraph(llm_provider=_HallucinationCatchingMockLLM(simulated_delay=0.0))
        state = SharedState(
            run_id="run-fnd-correct",
            goal="Stay within $100,000 budget",
            findings=[
                Finding(
                    finding_id="FND-FIN-001",
                    run_id="run-fnd-correct",
                    agent_name="FinancialModelingAgent",
                    topic="Budget Estimate",
                    claim="Requires $999M investment",
                    assertions=[Assertion(dimension="budget_usd", value=999000000)],
                    confidence=0.9,
                    status="active",
                )
            ],
        )
        state = await graph.verify_findings_node(state)

        assert len(state.finding_verifications) == 1
        fv = state.finding_verifications[0]
        assert fv.verdict == "auto_corrected"
        assert fv.hallucination_detected is True
        assert state.findings[0].claim == "Grounded claim matching $100K budget"
        assert state.findings[0].status == "revised"

    @pytest.mark.asyncio
    async def test_verify_findings_node_flags_structural_issues(self):
        graph = CoordinationStateGraph(llm_provider=MockLLMProvider(simulated_delay=0.0))
        state = SharedState(
            run_id="run-fnd-structural",
            goal="Evaluate project feasibility",
            findings=[
                Finding(
                    finding_id="FND-BAD-001",
                    run_id="run-fnd-structural",
                    agent_name="FinancialModelingAgent",
                    topic="Missing assertions test",
                    claim="Some vague statement",
                    assertions=[],
                    confidence=0.8,
                    status="active",
                ),
                Finding(
                    finding_id="FND-BAD-002",
                    run_id="run-fnd-structural",
                    agent_name="OperationsRiskAgent",
                    topic="Negative budget test",
                    claim="Invalid negative budget",
                    assertions=[Assertion(dimension="budget_usd", value=-50000)],
                    confidence=0.8,
                    status="active",
                ),
            ],
        )
        state = await graph.verify_findings_node(state)

        by_fid = {fv.finding_id: fv for fv in state.finding_verifications}
        assert any("No quantifiable assertions" in issue for issue in by_fid["FND-BAD-001"].issues_found)
        assert any("negative budget" in issue.lower() for issue in by_fid["FND-BAD-002"].issues_found)
