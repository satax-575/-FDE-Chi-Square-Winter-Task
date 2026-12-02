from sqlalchemy import select
from app.db.models import LeadTrace
from app.pipeline.orchestrator import process_lead
from tests.conftest import FakeDnsClient, FakeLlmProvider, FakeWebsiteClient


async def test_three_submissions_same_external_id_different_text(db_session):
    llm = FakeLlmProvider()
    results = []
    for idx in range(3):
        res = await process_lead(
            db_session,
            source="email",
            raw_text=f"Unique inquiry number {idx} about automation",
            external_id="EXT-100",
            llm_provider=llm,
            dns_client=FakeDnsClient(),
            website_client=FakeWebsiteClient(),
        )
        results.append(res)

    assert [r.status_code for r in results] == [201, 201, 201]
    assert len({r.response.lead_id for r in results}) == 3

    for r in results[1:]:
        traces = (
            await db_session.execute(
                select(LeadTrace).where(LeadTrace.lead_id == r.response.lead_id, LeadTrace.stage == "DEDUPE")
            )
        ).scalars().all()
        assert len(traces) == 1 and traces[0].status == "WARN"
