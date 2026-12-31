from types import SimpleNamespace

import pytest

from bankrotai.services.geo_bundle_review import review_candidates, review_selected_bundle_lots

A = "76:01:010101:1"
B = "76:01:010101:2"


def states(result):
    return {item["state"] for item in result["items"]}


def test_array_only_no_geometry_or_queue():
    result = review_candidates(processed=[A, B], retained=[B, A], region="76", description=None)
    assert states(result) == {"retained_array_only"}
    assert result["retained_links"] == 2
    assert result["verified_geometry"] == result["queue_tasks_created"] == 0
    assert A not in str(result) and B not in str(result)


@pytest.mark.parametrize("description", [
    f"Квартира {A} и помещение {B}",
    f"Доля квартиры {A}; соседний участок {B}",
    f"Квартира {A}; обременение {A}; земельный участок {B} и {A}",
])
def test_ambiguous_roles(description):
    assert states(review_candidates(processed=[A, B], retained=[A, B], region="76",
                                    description=description)) == {"ambiguous_role"}


def test_explicit_separate_labels_are_review_only():
    result = review_candidates(processed=[A, B], retained=[A, B], region="76",
                               description=f"Квартира {A}; земельный участок {B}")
    assert states(result) == {"role_candidate_needs_independent_geometry"}
    assert result["verified_geometry"] == 0


def test_array_mismatch_and_missing_receipt():
    kwargs = dict(processed=[A, B], region="76", description=f"Квартира {A}; здание {B}")
    assert states(review_candidates(**kwargs, retained=[A])) == {"source_projection_set_mismatch"}
    assert states(review_candidates(**kwargs, retained=None)) == {"source_array_unavailable"}


def test_region_conflict():
    assert states(review_candidates(processed=[A, B], retained=[A, B], region="50",
                                    description=None)) == {"region_conflict"}


class FakeSession:
    def __init__(self, source, **attrs):
        self.source = source
        self.row = SimpleNamespace(source_system="example", external_id="id", is_archived=False,
                                   auction_status="active", duplicate_of_id=None, address=None,
                                   cadastral_number=None, current_geo_lat=None, current_geo_lon=None,
                                   cadastral_numbers=[A, B], region_code="76")
        for key, value in attrs.items():
            setattr(self.row, key, value)

    def get(self, model, lot_id):
        return self.row

    def scalars(self, query):
        return self.source


def test_entry_exact_source_and_current_projection_guard():
    source = SimpleNamespace(is_active=True, is_archived=False, address=None, cadastral_number=None,
                             raw_data={"cadastral_numbers": [A, B]}, region_code="76", description=None)
    assert review_selected_bundle_lots(FakeSession([source]), [1])[0]["retained_links"] == 2
    assert review_selected_bundle_lots(FakeSession([source, source]), [1])[0]["status"] == "source_identity_unverified"
    assert review_selected_bundle_lots(FakeSession([source], current_geo_lat=57), [1])[0]["status"] == "not_current_bundle_only"
    assert review_selected_bundle_lots(FakeSession([source], source_system="fedresurs.ru"), [1])[0]["status"] == "not_current_bundle_only"
    with pytest.raises(ValueError):
        review_selected_bundle_lots(FakeSession([source]), [1, 1])
