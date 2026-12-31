from bankrotai.services.geo_address_structure import address_roles, structure_address
from bankrotai.services.geo_feature_precision import property_number

BASE = "Тверская область, г. Тверь, ул. Дарвина, "


def parse(address):
    return structure_address(address, role="object")


def kind_values(parsed):
    return {c.kind: c.value for c in parsed.components}


def test_components_and_variants_preserve_actual_locators():
    value = BASE + "д. 4, корп. 2, стр. 3, лит. А, пом. 75"
    result = parse(value)
    assert result.original == value
    assert result.ambiguity == ()
    assert kind_values(result) == {
        "region": "Тверская область", "locality": "город Тверь",
        "street": "улица дарвина", "house": "4", "corpus": "2",
        "building": "3", "litera": "А", "premise": "75",
    }
    assert result.variants[0].scope == "exact_address_candidate"
    assert result.variants[1].scope == "building_only_not_unit"
    assert "корпус 2" in result.variants[1].query
    assert "помещение" not in result.variants[1].query


def test_required_contrasts_and_legacy_false_merges():
    pairs = [
        (BASE+"д. 12А", BASE+"д. 12"),
        (BASE+"д. 12/1", BASE+"д. 12, к. 1"),
        (BASE+"д. 7, стр. 2", BASE+"д. 7, к. 2"),
        (BASE+"д. 7", BASE.replace("г. Тверь", "г. Ржев")+"д. 7"),
        (BASE+"д. 7, лит. А", BASE+"д. 7, лит. Б"),
        (BASE+"д. 7, кв. 1", BASE+"д. 7, кв. 2"),
        (BASE+"д. 7", BASE+"уч. 7"),
    ]
    for a, b in pairs:
        left, right = parse(a), parse(b)
        assert left.identity_key and right.identity_key
        assert left.identity_key != right.identity_key
    assert property_number(pairs[4][0]) == property_number(pairs[4][1])
    assert property_number(pairs[6][0]) == property_number(pairs[6][1])


def test_quarter_relative_and_plot_are_not_guessed_house():
    value = "Тверская область, Калининский район, д. Ивановка, кадастровый квартал 69:10:0001234, 150 м на север от ориентира: дом 12"
    result = parse(value)
    assert result.cadastral_quarters == ("69:10:0001234",)
    assert result.orientation and result.distances
    assert "house" not in kind_values(result)
    assert result.identity_key is None
    assert {v.scope for v in result.variants} == {"cadastral_quarter_area_only"}
    plot = parse("Тверская область, Калининский район, д. Ивановка, СНТ Луч, участок 15")
    assert kind_values(plot)["plot"] == "15"
    assert kind_values(plot)["snt"] == "СНТ Луч"
    assert "house" not in kind_values(plot)
    assert plot.identity_key


def test_unknown_roles_do_not_become_object_and_separate_exact_fields():
    grouped = address_roles({
        "Адрес имущества": BASE+"д. 4",
        "Адрес должника": BASE+"д. 5",
        "Адрес организатора торгов": BASE+"д. 6",
        "Место ознакомления": BASE+"д. 7",
        "address": BASE+"д. 8",
    })
    assert set(grouped) == {"object","debtor","organizer","inspection","unverified"}
    assert grouped["object"][0].identity_key
    assert all(not grouped[role][0].identity_key for role in grouped if role != "object")
    mixed = parse(BASE+"д. 4; адрес должника: "+BASE+"д. 5")
    assert "mixed_role_labels" in mixed.ambiguity
    assert not mixed.identity_key


def test_missing_house_and_region_conflict_not_exact():
    assert "property_locator_missing" in parse(BASE.rstrip(", ")).ambiguity
    assert not parse(BASE.rstrip(", ")).variants
    conflict = structure_address(BASE+"д. 4", role="object", region_hint="Ярославская область")
    assert "region_conflict" in conflict.ambiguity and not conflict.identity_key
    assert not parse("Тверская область, г. Тверь, ул. Дарвина, д. помещение").identity_key
    assert not parse(BASE+"д. 7, участок 8").identity_key


def test_abbreviation_and_expanded_form_same_structure():
    a = parse(BASE+"д. 4, корп. 2")
    b = parse("Тверская обл., город Тверь, улица Дарвина, дом 4, корпус 2")
    assert a.identity_key == b.identity_key

def test_saved_audit_entrypoint_preserves_scope_and_counts(tmp_path):
    import json
    from pathlib import Path
    import subprocess
    import sys

    script = Path(__file__).resolve().parents[1] / "scripts/audit_address_structure.py"
    rows = [
        {"source":"akosta.info","external_id":"lot1","object_id":"object1",
         "snapshot_at":"2026-12-31T16:00:00Z","field_label":"Адрес имущества",
         "address":BASE+"д. 7, лит. А"},
        {"source":"utender.ru","external_id":"lot2","object_id":"object2",
         "snapshot_at":"2026-12-31T16:00:00Z","address":BASE+"д. 7, лит. Б"},
        {"source":"tbankrot.ru","external_id":"forbidden","address":"ignored"},
        {"source":"fedresurs.ru","external_id":"forbidden2","address":"ignored"},
    ]
    sample = tmp_path / "sample.jsonl"
    sample.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    output = subprocess.check_output([sys.executable, str(script), str(sample)], text=True, encoding="utf-8",
                                     env={**__import__("os").environ, "PYTHONIOENCODING":"utf-8"})
    result = json.loads(output)
    assert result["unique_publication_rows"] == result["unique_known_canonical_ids_not_physical_truth"] == 2
    assert result["unique_native_keys_nonnull"] == 2
    assert result["counts"]["structured_exact_role_confirmed"] == 1
    assert result["counts"]["conditional_structured_exact"] == 2
    assert len(result["potential_legacy_signature_collisions_not_db_merges"]) == 1
    assert result["not_live_result"] is True


def test_saved_address_variants_with_rural_settlement_and_relative_distance():
    plot = parse("Республика Башкортостан, м.р-н Тестовый, с.п. Примерный сельсовет, с. Примерное, ул. Новая, з/у 27/1")
    assert plot.identity_key and kind_values(plot)["plot"] == "27/1"
    assert "rural_settlement" in kind_values(plot)
    relative = parse("Ростовская область, р-н Тестовый, 280 м западнее дома №23 ул. Примерная, п. Тестовый")
    assert relative.distances and not relative.identity_key
    assert "house" not in kind_values(relative)
    unlabelled = parse("Ростовская область, г. Тестовый, ул. Примерная, 33")
    assert kind_values(unlabelled)["unlabelled_locator"] == "33"
    assert "house" not in kind_values(unlabelled)
    assert not unlabelled.identity_key


def test_only_exact_role_labeled_clauses_are_separated():
    from bankrotai.services.geo_address_structure import labeled_address_roles
    grouped = labeled_address_roles("Письмо: адрес должника: "+BASE+"д. 2; Адрес имущества: "+BASE+"д. 4; Адрес должника: "+BASE+"д. 5")
    assert set(grouped) == {"object","debtor"}
    assert len(grouped["debtor"]) == 1
    assert kind_values(grouped["debtor"][0])["house"] == "5"


def test_both_production_and_offline_consensus_reject_conflicting_claims():
    from bankrotai.services.geo_address_structure import object_address_consensus
    from bankrotai.services.property_address_evidence import extract_asset_property_address
    pairs = [
        (BASE+"д. 12А", BASE+"д. 12", False),
        (BASE+"д. 12/1", BASE+"д. 12, к. 1", True),
        (BASE+"д. 7, стр. 2", BASE+"д. 7, к. 2", True),
        (BASE+"д. 7", BASE.replace("г. Тверь","г. Ржев")+"д. 7", True),
    ]
    for left, right, legacy_selects in pairs:
        current = extract_asset_property_address(title="местонахождение имущества: "+left,
            description="местонахождение имущества: "+right)
        # Before #1652, legacy_selects recorded three wrongly selected claims
        # (and the already rejected letter mismatch). The integrated fix
        # must now reject all four without changing that historical evidence.
        assert current is None, f"Historical selection: {legacy_selects}"
        assert object_address_consensus((parse(left),parse(right))) == "conflicting_address_components"
    assert object_address_consensus((parse(BASE+"д. 4"),parse(BASE+"дом 4"))) == "same_address_components"
    assert object_address_consensus((parse(BASE+"д. 4"),parse(BASE.rstrip(", ")))) == "unverified_or_ambiguous"
