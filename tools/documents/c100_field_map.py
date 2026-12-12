
FIELD_MAP: dict[str, str] = {
    "applicant1_first_name": "Text1",
    "applicant1_last_name": "Text2",
    "respondent1_first_name": "Text5",
    "respondent1_last_name": "Text6",

    "order_sought_nature": "Text Field 147",
    "order_type_child_arrangements": "Check Box 112",
    "order_type_prohibited_steps": "Check Box 113",
    "order_type_specific_issue": "Check Box 114",
    "risk_domestic_abuse": "Check Box 65",
    "risk_domestic_abuse_no": "Check Box 64",
    "risk_child_abduction": "Check Box 67",
    "risk_child_abduction_no": "Check Box 66",
    "risk_child_abuse": "Check Box 69",
    "risk_child_abuse_no": "Check Box 68",
    "risk_drugs_alcohol": "Check Box 71",
    "risk_drugs_alcohol_no": "Check Box 70",
    "risk_other_safety_welfare": "Check Box 73",
    "risk_other_safety_welfare_no": "Check Box 72",

    "hearing_urgent_without_notice": "Check Box 33",
    "hearing_urgent_without_notice_no": "Check Box 32",
    "hearing_a1_yes": "Check Box 31",
    "hearing_a1_no": "Check Box 30",
    "hearing_a2_yes": "Check Box 234",
    "hearing_a2_no": "Check Box 233",
    "hearing_a4_yes": "Check Box 35",
    "hearing_a4_no": "Check Box 34",
    "hearing_a5_yes": "Check Box 37",
    "hearing_a5_no": "Check Box 36",
    "hearing_a6_yes": "Check Box 43",
    "hearing_a6_no": "Check Box 42",
    "hearing_a7_yes": "Check Box 39",
    "hearing_a7_no": "Check Box 38",
    "hearing_a8_yes": "Check Box 41",
    "hearing_a8_no": "Check Box 40",

    "child1_first_name": "Text Field 148",
    "child1_last_name": "Text Field 149",
    "child1_dob": "Text Field 96",
    "child1_order_type": "Text Field 150",
    "child1_applicant_relationship": "Text Field 151",
    "child1_respondent_relationship": "Text Field 152",
    "child1_lives_with": "Text Field 151",
    "child1_spends_time_with": "Text Field 152",
    "child1_female": "Check Box 119",
    "child1_male": "Check Box 118",
    "child1_sex_dont_know": "Check Box 120",
    "child2_first_name": "Text Field 153",
    "child2_last_name": "Text Field 154",
    "child2_dob": "Text Field 97",
    "child2_order_type": "Text Field 155",
    "child2_applicant_relationship": "Text Field 156",
    "child2_respondent_relationship": "Text Field 157",
    "child2_lives_with": "Text Field 156",
    "child2_spends_time_with": "Text Field 157",
    "child2_female": "Check Box 123",
    "child2_male": "Check Box 122",
    "child2_sex_dont_know": "Check Box 121",
    "child3_first_name": "Text Field 158",
    "child3_last_name": "Text Field 159",
    "child3_dob": "Text Field 98",
    "child3_order_type": "Text Field 160",
    "child3_applicant_relationship": "Text Field 161",
    "child3_respondent_relationship": "Text Field 162",
    "child3_female": "Check Box 126",
    "child3_male": "Check Box 125",
    "child3_sex_dont_know": "Check Box 124",
    "child4_first_name": "Text Field 163",
    "child4_last_name": "Text Field 164",
    "child4_dob": "Text Field 99",
    "child4_order_type": "Text Field 165",
    "child4_applicant_relationship": "Text Field 166",
    "child4_respondent_relationship": "Text Field 167",
    "child4_female": "Check Box 129",
    "child4_male": "Check Box 128",
    "child4_sex_dont_know": "Check Box 127",

    "q1_2_yes": "Check Box 47",
    "q1_2_no": "Check Box 46",
    "q1_2_dont_know": "Check Box 48",
    "q1_3_yes": "Check Box 51",
    "q1_3_no": "Check Box 50",
    "q1_3_dont_know": "Check Box 49",
    "q1_4_yes": "Check Box 111",
    "q1_4_no": "Check Box 110",
    "parents_names": "Text Field 169",

    "parental_responsibility": "Text Field 170",
    "lives_with_applicant": "Check Box 76",
    "lives_with_respondent": "Check Box 75",
    "lives_with_other": "Check Box 74",
    "lives_with_address": "Text Field 171",

    "q2_1_no": "Check Box 77",
    "q2_2_yes": "Check Box 80",
    "q2_2_no": "Check Box 79",
    "q2_3_yes": "Check Box 82",
    "q2_3_no": "Check Box 81",

    "miam_exemption_domestic_abuse": "Check Box 1023",
    "miam_exemption_urgency": "Check Box 1025",
    "miam_exemption_other": "Check Box 1027",

    "miam_da_evidence_support_letter": "Check Box 1057",

    "urgency_risk_to_safety": "Check Box 1031",

    "without_notice_ground": "Check Box 1041",
    "additional_info_3f": "Text Field 172",

    "permission_applied_yes": "Check Box 132",
    "permission_required_no": "Check Box 131",
    "permission_now_sought": "Check Box 130",

    "why_application": "Text Field 181",

    "parenting_plan_yes": "Check Box 134",
    "no_parenting_plan": "Check Box 133",
    "urgent_order_sought": "Text Field 182",
    "urgent_hearing_reasons": "Text Field 183",

    "hours_for_hearing": "Text Field 184",
    "notify_efforts": "Text Field 185",
    "without_notice_reasons": "Text Field 186",
    "without_notice_fears": "Text Field 187",
    "frustrate_order_yes": "Check Box 140",
    "without_notice_not_possible_no": "Check Box 139",

    "frustrate_order_reasons_yes": "Check Box 142",
    "frustrate_order_reasons_no": "Check Box 141",
    "frustrate_order_reasons": "Text Field 188",

    "international_element_no": "Check Box 169",
    "scotland_element_no": "Check Box 173",
    "ni_element_no": "Check Box 175",

    "welsh_yes": "Check Box 162",
    "welsh_no": "Check Box 161",
    "interpreter_yes": "Check Box 164",
    "interpreter_no": "Check Box 163",
    "intermediary_yes": "Check Box 166",
    "intermediary_no": "Check Box 165",
    "disability_yes": "Check Box 168",
    "disability_no": "Check Box 167",
    "special_measures_separate_waiting_room": "Check Box 135",
    "special_measures_separate_entrance_exit": "Check Box 136",
    "special_measures_screen": "Check Box 137",
    "special_measures_video_link": "Check Box 138",

    "applicant1_dup_first_name": "Text Field 213",
    "applicant1_dup_last_name": "Text Field 214",
    "applicant1_dob": "Text Field 111",
    "applicant1_address_line1": "Text Field 1014",
    "applicant1_address_line2": "Text Field 1013",
    "applicant1_address_line3": "Text Field 1012",
    "applicant1_county": "Text Field 1011",
    "applicant1_postcode": "Text Field 1010",
    "applicant1_female": "Check Box 203",
    "applicant1_male": "Check Box 202",

    "applicant1_phone": "Text Field 114",
    "applicant1_email": "Text Field 118",

    "respondent1_dup_first_name": "Text Field 223",
    "respondent1_dup_last_name": "Text Field 224",
    "respondent1_dob": "Text Field 126",
    "respondent1_address_line1": "Text Field 1029",
    "respondent1_address_line2": "Text Field 1028",
    "respondent1_address_line3": "Text Field 1027",
    "respondent1_county": "Text Field 1026",
    "respondent1_postcode": "Text Field 1025",
    "respondent1_male": "Check Box 2012",

    "respondent1_phone": "Text Field 125",
    "respondent1_phone_unknown": "Check Box 2015",
    "respondent1_email": "Text Field 123",
    "respondent1_email_unknown": "Check Box 2016",
    "respondent1_lived_5_years_yes": "Check Box 2011",
    "respondent1_lived_5_years_no": "Check Box 2010",
    "respondent1_lived_5_years_unknown": "Check Box 2017",

    "solicitor_reference": "Text Field 250",

    "checklist_1": "Check Box 88",
    "checklist_2": "Check Box 90",
    "checklist_3": "Check Box 104",
    "checklist_4": "Check Box 92",
    "checklist_5": "Check Box 94",
    "checklist_6": "Check Box 96",
    "checklist_7": "Check Box 98",
    "checklist_8": "Check Box 100",
    "checklist_9": "Check Box 102",

    "statement_date": "Text Field 132",
}

SOLICITOR_REFERENCE_FIELD = FIELD_MAP["solicitor_reference"]

RISK_OF_HARM_BOXES = {
    "domestic_abuse": (FIELD_MAP["risk_domestic_abuse"], FIELD_MAP["risk_domestic_abuse_no"]),
    "child_abduction": (FIELD_MAP["risk_child_abduction"], FIELD_MAP["risk_child_abduction_no"]),
    "child_abuse": (FIELD_MAP["risk_child_abuse"], FIELD_MAP["risk_child_abuse_no"]),
    "substance_misuse": (FIELD_MAP["risk_drugs_alcohol"], FIELD_MAP["risk_drugs_alcohol_no"]),
    "other_safety_welfare": (FIELD_MAP["risk_other_safety_welfare"], FIELD_MAP["risk_other_safety_welfare_no"]),
}
_M = FIELD_MAP
OWNER_DEFAULTS: dict[str, tuple[object, tuple[str, ...]]] = {
    _M["risk_domestic_abuse"]: (True, (_M["risk_domestic_abuse_no"],)),
    _M["hearing_a1_no"]: (True, (_M["hearing_a1_yes"],)),
    _M["hearing_a2_no"]: (True, (_M["hearing_a2_yes"],)),
    _M["hearing_a4_no"]: (True, (_M["hearing_a4_yes"],)),
    _M["hearing_a5_no"]: (True, (_M["hearing_a5_yes"],)),
    _M["hearing_a6_no"]: (True, (_M["hearing_a6_yes"],)),
    _M["hearing_a7_no"]: (True, (_M["hearing_a7_yes"],)),
    _M["hearing_a8_no"]: (True, (_M["hearing_a8_yes"],)),
    _M["q1_2_dont_know"]: (True, (_M["q1_2_yes"], _M["q1_2_no"])),
    _M["q1_3_dont_know"]: (True, (_M["q1_3_yes"], _M["q1_3_no"])),
    _M["q2_2_no"]: (True, (_M["q2_2_yes"],)),
    _M["q2_3_yes"]: (True, (_M["q2_3_no"],)),
    _M["miam_exemption_domestic_abuse"]: (True, ()),
    _M["miam_exemption_urgency"]: (True, ()),
    _M["miam_exemption_other"]: (True, ()),
    _M["miam_da_evidence_support_letter"]: (True, ()),
    _M["urgency_risk_to_safety"]: (True, ()),
    _M["permission_required_no"]: (True, (_M["permission_applied_yes"], _M["permission_now_sought"])),
    _M["why_application"]: ("Please see witness statement attached.", ()),
    _M["hours_for_hearing"]: ("48", ()),
    _M["notify_efforts"]: ("None", ()),
    _M["without_notice_not_possible_no"]: (True, (_M["frustrate_order_yes"],)),
    _M["frustrate_order_reasons_no"]: (True, (_M["frustrate_order_reasons_yes"],)),
    _M["respondent1_lived_5_years_unknown"]: (True, (_M["respondent1_lived_5_years_yes"], _M["respondent1_lived_5_years_no"])),
    _M["special_measures_separate_waiting_room"]: (True, ()),
    _M["special_measures_separate_entrance_exit"]: (True, ()),
    _M["special_measures_screen"]: (True, ()),
    _M["special_measures_video_link"]: (True, ()),
    "Check Box 237": (True, ("Check Box 235",)),
    "Check Box 239": (True, ("Check Box 238",)),
}
INTERPRETER_FOR_APPLICANT = "Check Box 210"
INTERPRETER_LANGUAGE = "Text Field 210"
CLOSED_FIELDS: dict[str, str] = {
    **dict.fromkeys(("Check Box 1032", "Check Box 1033", "Check Box 1034", "Check Box 1035", "Check Box 1036", "Check Box 1037",
                     "Check Box 1038"), "3c: only the first box (risk to life, liberty or physical safety) is ticked"),
    **dict.fromkeys(("Check Box 1024", "Check Box 1029", "Check Box 1030"), "3b stays empty: nothing in 3b is ticked"),
    "Check Box 140": "6.6 stays empty: 6.5 carries the reasons",
    "Text Field 187": "6.6 stays empty: 6.5 carries the reasons",
    "Check Box 142": "6.7 stays empty: 6.5 carries the reasons",
    "Text Field 188": "6.7 stays empty: 6.5 carries the reasons",
    **dict.fromkeys(("Check Box 2010", "Check Box 2011", "Text Field 227"), "12.1 lived there more than 5 years stays empty"),
    **dict.fromkeys(("Text Field 172", "Text Field 173"), "3f and 3g stay empty"),
    "Check Box 2026": "14.1: the firm is acting, the standing answers tick Yes",
    **dict.fromkeys(("Check Box 133", "Check Box 134"), "5.5 parenting plan stays empty"),
    **dict.fromkeys((
        "Text Field 189", "Text Field 190", "Text Field 191", "Text Field 192", "Text Field 193", "Text Field 194", "Text Field 110",
        "Text Field 195", "Check Box 144", "Check Box 143", "Check Box 146", "Check Box 145", "Check Box 148", "Check Box 147",
        "Check Box 150", "Check Box 149", "Check Box 152", "Check Box 151", "Check Box 154", "Check Box 153", "Check Box 156",
        "Check Box 155", "Check Box 158", "Check Box 157", "Check Box 160", "Check Box 159", "Check Box 177",
    ), "section 7 applies only when A4 is Yes"),
    **dict.fromkeys((
        "Check Box 170", "Check Box 169", "Text Field 196", "Check Box 174", "Check Box 173", "Text Field 197",
        "Check Box 176", "Check Box 175", "Text Field 198",
    ), "section 8 applies only when A6 or A7 is Yes"),
    **dict.fromkeys((f"Check Box {n}" for n in range(87, 105)), "section 15 is the form's own checklist: a person ticks it"),
}
C8_APPLICANT_CONTACT_FIELDS = frozenset({
    _M["applicant1_address_line1"], _M["applicant1_address_line2"], _M["applicant1_address_line3"],
    _M["applicant1_county"], _M["applicant1_postcode"], _M["applicant1_phone"], _M["applicant1_email"],
    "Check Box 205", "Check Box 204", "Text Field 217",
})
DONT_KNOW_IF_EMPTY = {
    _M["respondent1_phone"]: _M["respondent1_phone_unknown"],
    _M["respondent1_email"]: _M["respondent1_email_unknown"],
}

URGENT_HEARING_BOXES = (FIELD_MAP["hearing_urgent_without_notice"], FIELD_MAP["hearing_urgent_without_notice_no"])
SECTION6_ANSWER_FIELDS = frozenset({
    "Text Field 182", "Text Field 183", "Text Field 184", "Text Field 185", "Text Field 186",
})
APPLICANT1_ADDRESS_FIELDS = {
    "line1": FIELD_MAP["applicant1_address_line1"], "line2": FIELD_MAP["applicant1_address_line2"],
    "town": FIELD_MAP["applicant1_address_line3"], "county": FIELD_MAP["applicant1_county"],
    "postcode": FIELD_MAP["applicant1_postcode"],
}
RESPONDENT1_ADDRESS_FIELDS = {
    "line1": FIELD_MAP["respondent1_address_line1"], "line2": FIELD_MAP["respondent1_address_line2"],
    "town": FIELD_MAP["respondent1_address_line3"], "county": FIELD_MAP["respondent1_county"],
    "postcode": FIELD_MAP["respondent1_postcode"],
}

ORDER_TYPE_BOXES = {
    "CAO": FIELD_MAP["order_type_child_arrangements"],
    "PSO": FIELD_MAP["order_type_prohibited_steps"],
    "SIO": FIELD_MAP["order_type_specific_issue"],
}
CHILD_ROWS = 4
CHILD_ROW_FIELDS: tuple[dict[str, str], ...] = tuple(
    {part: FIELD_MAP[f"child{n}_{part}"] for part in (
        "first_name", "last_name", "dob", "female", "male", "sex_dont_know", "order_type",
        "applicant_relationship", "respondent_relationship")}
    for n in range(1, CHILD_ROWS + 1)
)
CHILD_IDENTITY_PARTS = ("first_name", "last_name", "dob", "female", "male", "sex_dont_know", "order_type",
                        "applicant_relationship", "respondent_relationship")
ORDER_NAMES = {"CAO": "Child Arrangements Order", "PSO": "Prohibited Steps Order", "SIO": "Specific Issue Order"}

COURT_ONLY_FIELDS = frozenset({"Text Field 1", "Text Field 2"})
COURT_ONLY_REASON = "to be completed by the court"

APPLICANT2_FIELDS = frozenset({
    "Text3", "Text4",
    "Text Field 218", "Text Field 219", "Text Field 220", "Check Box 209", "Check Box 208", "Text Field 122",
    "Text Field 221",
    "Text Field 1019", "Text Field 1018", "Text Field 1017", "Text Field 1016", "Text Field 1015", "Text Field 121",
    "Text Field 119", "Check Box 207", "Check Box 206", "Text Field 222",
})
RESPONDENT2_FIELDS = frozenset({
    "Text7", "Text8",
    "Text Field 228", "Text Field 229", "Text Field 230", "Check Box 2025", "Check Box 2024", "Text Field 130",
    "Check Box 2023", "Text Field 231",
    "Text Field 1034", "Text Field 1033", "Text Field 1032", "Text Field 1031", "Text Field 1030", "Text Field 129",
    "Check Box 2022", "Text Field 127", "Check Box 2021",
    "Check Box 2020", "Check Box 2019", "Check Box 2018", "Text Field 232",
})
SECTION13_PERSON1_FIELDS = frozenset({
    "Text Field 233", "Text Field 234", "Text Field 235", "Check Box 2030", "Check Box 2029", "Text Field 133",
    "Check Box 2028", "Text Field 1044", "Text Field 1043", "Text Field 1042", "Text Field 1041", "Text Field 1040",
    "Check Box 2031", "Text Field 259", "Check Box 2037", "Text Field 258", "Check Box 2036", "Text Field 236",
})
SECTION13_PERSON2_FIELDS = frozenset({
    "Text Field 237", "Text Field 238", "Text Field 239", "Check Box 2035", "Check Box 2034", "Text Field 137",
    "Check Box 2033", "Text Field 1049", "Text Field 1048", "Text Field 1047", "Text Field 1046", "Text Field 1045",
    "Check Box 2032", "Text Field 261", "Check Box 2039", "Text Field 260", "Check Box 2038", "Text Field 240",
})
SECTION13_CHILD1_FIELDS = frozenset({
    "Text Field 241", "Check Box 215", "Text Field 134", "Check Box 214", "Check Box 213", "Text Field 242", "Text Field 243",
})
SECTION13_CHILD2_FIELDS = frozenset({
    "Text Field 244", "Check Box 218", "Text Field 135", "Check Box 217", "Check Box 216", "Text Field 245", "Text Field 246",
})
SECTION13_FIELDS = SECTION13_PERSON1_FIELDS | SECTION13_PERSON2_FIELDS | SECTION13_CHILD1_FIELDS | SECTION13_CHILD2_FIELDS

OTHER_APPLICANTS_KEY = "other_applicants"
OTHER_RESPONDENTS_KEY = "other_respondents"
OTHERS_TO_NOTIFY_KEY = "others_to_notify"
OTHER_CHILDREN_KEY = "other_children_not_in_application"


def _named(items) -> int:
    count = 0
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            item = " ".join(str(item.get(k) or "") for k in ("full_name", "first_names", "last_name"))
        if str(item or "").strip():
            count += 1
    return count


def blocked_fields(facts: dict | None) -> dict[str, str]:
    facts = facts if isinstance(facts, dict) else {}
    applicants = _named(facts.get(OTHER_APPLICANTS_KEY))
    respondents = _named(facts.get(OTHER_RESPONDENTS_KEY))
    others = _named(facts.get(OTHERS_TO_NOTIFY_KEY))
    children = _named(facts.get(OTHER_CHILDREN_KEY))
    blocked: dict[str, str] = dict.fromkeys(COURT_ONLY_FIELDS, COURT_ONLY_REASON)
    for fields, opened, why in (
        (APPLICANT2_FIELDS, applicants >= 1, "no second applicant in the facts"),
        (RESPONDENT2_FIELDS, respondents >= 1, "no second respondent in the facts"),
        (SECTION13_PERSON1_FIELDS, others >= 1, "section 13: no other person to be given notice"),
        (SECTION13_PERSON2_FIELDS, others >= 2, "section 13: no second other person to be given notice"),
        (SECTION13_CHILD1_FIELDS, children >= 1, "section 13: no other child outside the application"),
        (SECTION13_CHILD2_FIELDS, children >= 2, "section 13: no second other child outside the application"),
    ):
        if not opened:
            blocked.update(dict.fromkeys(fields, why))
    return blocked
