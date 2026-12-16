"""
rca - AugMaint diagnostic RCA on LangGraph.

Phase 0 (legacy mode): today's single-call Bedrock RCA wrapped in a graph.
Phase 1 (grounded mode): evidence pack with ids, gates G1-G3, deterministic rules for
severity / priority / downtime, validated AI explanation, grounding badge, evidence-hash cache.

Entry points:
    rca.graph.build_graph(mode="grounded" | "legacy")
    python -m rca.cli --help
See docs/platform/langgraph_framework.md.
"""

__all__ = ["graph", "state"]
