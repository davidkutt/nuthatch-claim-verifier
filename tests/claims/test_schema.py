from nuthatch.claims.schema import (
    CLAIM_TYPES,
    HARD_FACT_TYPES,
    ExtractedClaim,
    claim_from_dict,
)

SKIPPED = ("scope_payout", "prose", "decision")


def test_hard_fact_types_are_the_seven_types_of_the_research_flow() -> None:
    assert HARD_FACT_TYPES == (
        "identifier",
        "severity",
        "weakness",
        "version",
        "date",
        "product",
        "taxonomy",
    )
    assert set(HARD_FACT_TYPES) < set(CLAIM_TYPES)


def test_extracted_claim_type_description_lists_only_the_seven() -> None:
    description = ExtractedClaim.model_fields["type"].description
    assert description is not None
    for claim_type in HARD_FACT_TYPES:
        assert claim_type in description
    for claim_type in SKIPPED:
        assert claim_type not in description


def test_skipped_types_stay_valid_claims_for_saved_extractions() -> None:
    # A run folder written by an earlier version, or a code-made decision claim, keeps its type.
    for claim_type in SKIPPED:
        claim = claim_from_dict(
            {
                "claim_id": "c-0001",
                "note_path": "a.md",
                "lines": (1, 1),
                "quote": "x",
                "text": "x",
                "type": claim_type,
            }
        )
        assert claim.type == claim_type
