from bankrotai.connectors.etp_sources.electro_address import electro_address


def test_only_one_property_location():
    first = "Дом по адресу: г. Омск, ул. Садовая, дом 5"
    assert electro_address(first + ". Площадь 90 м²") == "г. Омск, ул. Садовая, дом 5"
    assert electro_address(first + ". Адрес: г. Омск, улица Садовая, д. 5")
    assert not electro_address(first + ". Адрес: г. Омск, ул. Садовая, д. 7")
    assert not electro_address("Организатор по адресу: г. Омск, ул. Садовая, дом 5")
    assert not electro_address("Адрес: Московская область, с/ т")


def test_external_landmark_is_not_location():
    title = ("Ориентир за пределами участка. Участок находится примерно в 120 м, "
             "по направлению на север от ориентира. Почтовый адрес ориентира: д. Зачатье")
    assert electro_address(title) == "д. Зачатье (участок в 120 м на север от ориентира)"


def test_multi_room_building_query():
    from bankrotai.services.geo_multi_address import building_query, common_region_address

    street = "г. Томск, ул. Александра Угрюмова, д. "
    assert building_query(street + "7/1, помещения 11–14, 17. Количество: 1") == "г. Томск, ул. Угрюмова, д. 7/1"
    assert not common_region_address(building_query(street + "7–9, помещения 11–14"))
    assert not common_region_address(building_query(street + "7, помещения 11–14, д. 9"))
    other = street.replace("Томск", "Омск") + "7"
    assert building_query(other) == other
    assert common_region_address("Томск, улица Угрюмова, 7/1, Томская область")
    assert building_query("634015, " + other) == other


def test_whole_room_with_accessory_land_share():
    from bankrotai.services.real_estate_filter import has_disallowed_real_estate_terms as rejected

    lot = "Нежилое помещение, площадь 25,1 кв.м. и 1/52 доли на земельный участок"
    assert not rejected(lot, lot)
    assert not rejected("Жилое помещение с долей в праве собственности на земельный участок")
    assert rejected("1/4 доли в праве на " + lot)
    assert rejected(lot + " и 1/2 доли квартиры")
    assert rejected(lot + ", объект культурного наследия")
    assert rejected("1/52 доли на земельный участок")
    assert rejected("Нежилое помещение и 1/2 доли на жилой дом")
