"""整批准入判定的纯折叠：一批目标的整体结论与逐 unit 转述。"""

import pytest
from hypothesis import given
from hypothesis import strategies as st

from lib.generation.batch_admission import (
    BatchAdmission,
    BatchAdmissionDecision,
    UnitAdmissionTicket,
)
from lib.generation.generation_result import (
    GenerationAction,
    GenerationProblem,
    GenerationProblemCode,
    GenerationSelectionMode,
)
from server.services.admission.video_quote import quote_sheet


def _admission(*tickets: UnitAdmissionTicket) -> BatchAdmission:
    return BatchAdmission(
        operation="generate_reference_videos_batch",
        selection=GenerationSelectionMode.MISSING_ONLY,
        tickets=tickets,
    )


def _confirmation_ticket(
    unit_id: str,
    *,
    request: int,
    amount: float | None = None,
    currency: str = "USD",
    unpriced_reason: str | None = None,
):
    return UnitAdmissionTicket(
        unit_id=unit_id,
        problems=(
            GenerationProblem(
                code="reference_duration_confirmation_required",
                detail="档位与剧本时长不一致",
                action=GenerationAction.CONFIRM_REQUEST_DURATION,
                params={"request_duration": request},
            ),
        ),
        request_duration_seconds=request,
        request_cost=(
            {"amount": None, "currency": None, "request_duration_seconds": request, "unpriced_reason": unpriced_reason}
            if unpriced_reason is not None
            else None
            if amount is None
            else {"amount": amount, "currency": currency, "request_duration_seconds": request}
        ),
    )


_OVERFLOW = GenerationProblem(
    code="video_reference_images_exceeded",
    detail="参考图 5 张，上限 4 张",
    action=GenerationAction.FIX_INPUT,
)
_UNUSABLE = GenerationProblem(
    code=GenerationProblemCode.UNIT_INPUT_UNUSABLE,
    detail="缺分镜图",
    action=GenerationAction.GENERATE_DEPENDENCY,
)


@pytest.mark.invariant
@given(targets=st.lists(st.tuples(st.booleans(), st.booleans(), st.booleans()), min_size=1, max_size=6))
def test_overflow_withdrawal_agrees_with_the_batch_quote(targets):
    tickets = []
    holding = []
    confirm = []
    eligible = []
    for index, (overflow, unusable, changed_tier) in enumerate(targets):
        unit_id = f"E1U{index + 1}"
        problems = []
        if overflow:
            problems.append(_OVERFLOW)
        if unusable:
            problems.append(_UNUSABLE)
        if changed_tier:
            problems.extend(_confirmation_ticket(unit_id, request=8).problems)
        tickets.append(UnitAdmissionTicket(unit_id, problems=tuple(problems), request_duration_seconds=8))
        if unusable or (changed_tier and not overflow):
            holding.append(unit_id)
        if not overflow and not unusable:
            eligible.append(unit_id)
            if changed_tier:
                confirm.append(unit_id)

    admission = _admission(*tickets)
    sheet = quote_sheet(admission)
    submittable = bool(eligible) and not any(unusable for _, unusable, _ in targets)
    assert sheet.submittable == submittable
    assert tuple(holding) == admission.holding_unit_ids
    assert [uid for tier in admission.confirmation_tiers() for uid in tier.unit_ids] == confirm
    if not submittable:
        assert admission.decision is BatchAdmissionDecision.BLOCKED
    elif confirm:
        assert admission.decision is BatchAdmissionDecision.CONFIRMATION_REQUIRED
    else:
        assert admission.decision is BatchAdmissionDecision.ADMITTED


def test_confirmation_tiers_group_by_request_duration_with_totals():
    admission = _admission(
        _confirmation_ticket("E1U1", request=8, amount=0.8),
        _confirmation_ticket("E1U2", request=8, amount=0.8),
        _confirmation_ticket("E1U3", request=12, amount=1.2),
        UnitAdmissionTicket(unit_id="E1U4"),
    )

    tiers = admission.confirmation_tiers()

    assert [(tier.request_duration_seconds, tier.unit_count, tier.cost_amount) for tier in tiers] == [
        (8, 2, pytest.approx(1.6)),
        (12, 1, pytest.approx(1.2)),
    ]
    assert tiers[0].unit_ids == ("E1U1", "E1U2")
    assert tiers[0].cost_currency == "USD"


def test_a_tier_totals_the_quoted_members_and_counts_the_unquoted_ones():
    """档位合计只含已报价的单元，没有报价的单元数另列：用户看得出合计只是下限，按申请秒数跨档的确认不变。"""

    admission = _admission(
        _confirmation_ticket("E1U1", request=8, amount=0.8),
        _confirmation_ticket("E1U2", request=8),
        _confirmation_ticket("E1U3", request=8, unpriced_reason="no_usage_estimate"),
    )

    tier = admission.confirmation_tiers()[0]

    assert admission.decision is BatchAdmissionDecision.CONFIRMATION_REQUIRED
    assert tier.unit_count == 3
    assert tier.cost_amount == pytest.approx(0.8)
    assert tier.cost_currency == "USD"
    assert tier.unpriced_count == 2
    assert tier.to_payload()["unpriced_count"] == 2


def test_a_tier_without_any_quoted_member_reports_no_total():
    admission = _admission(
        _confirmation_ticket("E1U1", request=8, unpriced_reason="missing_rate"),
        _confirmation_ticket("E1U2", request=8),
    )

    tier = admission.confirmation_tiers()[0]

    assert (tier.unit_count, tier.cost_amount, tier.cost_currency, tier.unpriced_count) == (2, None, None, 2)


def test_a_fully_quoted_tier_has_no_unpriced_members():
    admission = _admission(_confirmation_ticket("E1U1", request=8, amount=0.8))

    assert admission.confirmation_tiers()[0].unpriced_count == 0


def test_quoted_total_sums_every_unit_by_currency_and_counts_the_unquoted():
    """确认框的预估费用覆盖整批：已通过与待确认的单元都按各自报价计入，币种分开，没有报价的另数。"""

    admission = _admission(
        UnitAdmissionTicket(unit_id="E1U1", request_cost={"amount": 0.5, "currency": "USD"}),
        _confirmation_ticket("E1U2", request=8, amount=0.8),
        _confirmation_ticket("E1U3", request=8, amount=7.0, currency="CNY"),
        _confirmation_ticket("E1U4", request=8, unpriced_reason="missing_rate"),
        UnitAdmissionTicket(unit_id="E1U5"),
    )

    total, unpriced = admission.quoted_total()

    assert total == {"USD": pytest.approx(1.3), "CNY": pytest.approx(7.0)}
    assert unpriced == 2


def test_quoted_total_drops_zero_amounts():
    admission = _admission(UnitAdmissionTicket(unit_id="E1U1", request_cost={"amount": 0, "currency": "USD"}))

    assert admission.quoted_total() == ({}, 0)


def test_a_tier_quoted_in_two_currencies_reports_no_total():
    """币种不一的报价加不出一个数：合计与币种一起留空，不给出无从解读的金额。"""

    admission = _admission(
        _confirmation_ticket("E1U1", request=8, amount=1.0, currency="USD"),
        _confirmation_ticket("E1U2", request=8, amount=7.0, currency="CNY"),
    )

    tier = admission.confirmation_tiers()[0]

    assert tier.unit_count == 2
    assert tier.cost_amount is None
    assert tier.cost_currency is None
