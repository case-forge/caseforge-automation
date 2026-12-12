import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from documents import note_proofread as npr


def reply(items, todos=()):
    return "\n".join([f"{n} | {h} | {t}" for n, t, h in items] + [f"TODO {n} | {w}" for n, w in todos])


def test_split_keeps_every_word_and_does_not_break_numbers_or_abbreviations():
    text = "asked about Mr. Smith, e.g. the order. call back at 9.30 tomorrow! told her.\nno update"
    parts = npr.split_sentences(text)
    assert parts == ["asked about Mr. Smith, e.g. the order.", "call back at 9.30 tomorrow!", "told her.", "no update"]
    assert " ".join(parts).split() == text.split()


def test_a_spelling_fix_is_faithful():
    assert npr.sentence_violations("asked whther R had been served, via whatsapp", "Asked whether R had been served, via WhatsApp.") == []


def test_an_added_word_is_caught():
    problems = npr.sentence_violations("told her will chase up with court", "Told her I will chase up with the court and inform the client.")
    assert any("not the caseworker's" in p for p in problems)


def test_a_dropped_word_is_caught():
    assert any("missing" in p for p in npr.sentence_violations("client refused to sign the order", "Client refused to sign."))


def test_a_changed_number_is_caught():
    assert npr.sentence_violations("hearing 11am on 8 sep", "Hearing 11am on 9 Sep.")


def test_acronyms_are_not_mistaken_for_typos():
    assert npr.sentence_violations("sent SOS to R", "Sent SOS to R.") == []


def test_good_reply_is_sorted_by_heading_and_todo_is_the_callers_own_sentence():
    sentences = ["asked whther R had been served", "told her we would inform her when served"]
    ask = lambda prompt: reply([(1, "Asked whether R had been served.", "instructions"), (2, "Told her we would inform her when served.", "advice")], [(2, "us")])
    result = npr.proofread(sentences, ask)
    assert result.flags == []
    assert result.fields() == {"instructions_received": "Asked whether R had been served.", "advice_given": "Told her we would inform her when served.", "action_agreed": ""}
    assert [(t.who, t.text) for t in result.todos] == [("us", "Told her we would inform her when served.")]


def test_a_failing_sentence_is_retried_with_the_fault_named_then_kept_as_typed():
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return reply([(1, "Told her I will chase up with the court immediately.", "advice")])

    result = npr.proofread(["told her will chase up with court"], ask)
    assert len(prompts) == 2 and "sentence 1:" in prompts[1]
    assert result.items[0].as_typed and result.items[0].text == "told her will chase up with court"
    assert result.flags and "kept as typed" in result.flags[0]


def test_only_the_failing_sentence_is_kept_as_typed():
    ask = lambda prompt: reply([(1, "Wants update on NMO.", "instructions"), (2, "Totally different words here.", "advice")])
    result = npr.proofread(["wants update on NMO", "no update since 8 sep"], ask)
    assert [(i.n, i.as_typed) for i in result.items] == [(1, False), (2, True)]


def test_a_sentence_left_out_or_an_unreadable_reply_fails_safe():
    result = npr.proofread(["one thing", "another thing"], lambda p: "not json at all")
    assert [i.as_typed for i in result.items] == [True, True] and len(result.flags) == 2
    result = npr.proofread(["one thing", "another thing"], lambda p: reply([(1, "One thing.", "instructions")]))
    assert [i.as_typed for i in result.items] == [False, True]


def test_a_long_sentence_may_come_back_as_parts_under_different_headings():
    ask = lambda p: reply([(1, "Client called.", "instructions"), (1, "Told her to email in.", "advice")])
    result = npr.proofread(["client called, told her to email in"], ask)
    assert result.fields()["instructions_received"] == "Client called."
    assert result.fields()["advice_given"] == "Told her to email in."


def test_unknown_heading_falls_back_to_instructions():
    ask = lambda p: reply([(1, "Wants update.", "summary")])
    assert npr.proofread(["wants update"], ask).items[0].heading == "instructions"


def test_short_typed_word_corrected_to_a_longer_one_is_the_same_word():
    assert npr.sentence_violations("legl id could be withdrawn", "Legal aid could be withdrawn.") == []


def test_a_dropped_word_that_looks_like_a_function_word_is_still_caught():
    assert any("missing" in p for p in npr.sentence_violations("client refused to sign the order", "Client refused to sign."))


def test_a_reply_may_contain_quotes_and_pipes_in_the_text():
    ask = lambda p: reply([(1, 'Letter says "LAA only" within 14 days.', "instructions")])
    assert npr.proofread(['letter says "LAA only" within 14 days'], ask).flags == []


def test_a_model_that_talks_and_repeats_its_answer_is_read_from_the_last_complete_pass():
    chatter = "1 | instructions | Social worker called.\n2 | instructions | Asked if she could come.\nWait, let me check.\n" \
              "Final answer:\n1 | instructions | Social worker called.\n2 | instructions | Asked if she could come.\nTODO 2 | us"
    result = npr.proofread(["Social worker called.", "asked if she could come"], lambda p: chatter)
    assert result.flags == [] and [i.text for i in result.items] == ["Social worker called.", "Asked if she could come."]
    assert [t.n for t in result.todos] == [2]


def test_the_last_answer_block_is_the_one_read():
    raw = "1 | instructions | Wrong draft.\nANSWER\n1 | instructions | Asked if she could come.\nEND\nWait, one more thought.\n1 | instructions | Other."
    assert npr.proofread(["asked if she could come"], lambda p: raw).items[0].text == "Asked if she could come."


def test_chatter_between_two_attempts_at_the_same_sentence_does_not_double_it():
    raw = "1 | instructions | Ask if she could come.\nWait, let me redo that.\n1 | instructions | Asked if she could come."
    result = npr.proofread(["asked if she could come"], lambda p: raw)
    assert result.flags == [] and result.items[0].text == "Asked if she could come."


def test_dropping_a_negation_is_caught():
    assert npr.sentence_violations("client did not sign the order", "Client did sign the order.")
    assert npr.sentence_violations("she cant attend", "She can attend.")


def test_swapping_a_pronoun_or_small_word_is_caught():
    assert npr.sentence_violations("told him to ask court", "Told her to ask court.")
    assert npr.sentence_violations("agreed but wants time", "Agreed and wants time.")
    assert npr.sentence_violations("she will send it", "She would send it.")


def test_reordering_is_caught():
    assert npr.sentence_violations("client called then court called", "Court called then client called.")


def test_adding_a_subject_or_article_is_caught():
    assert npr.sentence_violations("told her will chase up", "I told her I will chase up.")
    assert npr.sentence_violations("wants update on NMO", "Wants an update on NMO.")


def test_typos_in_small_words_may_be_fixed_and_ampersand_is_and():
    assert npr.sentence_violations("she wold sign teh form & send it", "She would sign the form and send it.") == []


def test_run_together_and_split_words():
    assert npr.sentence_violations("went inthe courtroom and called theusher", "Went in the courtroom and called the usher.") == []
    assert npr.sentence_violations("went in the court room", "Went in the courtroom.") == []


def test_apostrophes_abbreviations_and_capitals_are_free():
    assert npr.sentence_violations("shes ok. eg dont know. R didnt come", "She's OK. E.g. don't know. R didn't come.") == []


def test_a_homophone_or_longer_word_swap_is_caught():
    assert npr.sentence_violations("refused the order", "Refused the other.")
    assert npr.sentence_violations("hearing on monday", "Hearing on Tuesday.")


def test_numbers_must_match_exactly():
    problems = npr.sentence_violations("call at 9.30 about 3 orders", "Call at 9.30 about 4 orders.")
    assert any("number" in p for p in problems)


def test_a_space_in_the_wrong_place_is_a_regroup_not_an_edit():
    assert npr.sentence_violations("issues on ban k accounts", "Issues on bank accounts.") == []
    assert npr.sentence_violations("not looking fo ra solicitor", "Not looking for a solicitor.") == []
    assert npr.sentence_violations("went to update", "Went to an update.")


def test_he_and_she_cannot_be_swapped_even_as_a_contraction():
    assert npr.sentence_violations("hes unhappy", "She's unhappy.")


def test_long_function_words_may_be_two_slips_away_short_ones_one():
    assert npr.sentence_violations("to ask wgheher we informed her", "To ask whether we informed her.") == []
    assert npr.sentence_violations("email fo 2/10", "Email of 2/10.") == []
    assert npr.sentence_violations("unhappy wot response", "Unhappy with response.")
    assert npr.sentence_violations("we ould pass on", "We would pass on.") == []


def test_a_lower_case_word_is_not_turned_into_an_acronym_unless_it_is_a_house_one():
    assert npr.sentence_violations("only 9:30 or 1:30 ws available", "Only 9:30 or 1:30 WS available.")
    assert npr.sentence_violations("got an nmo and the dwp letter", "Got an NMO and the DWP letter.") == []
    assert npr.sentence_violations("sent SOS and then sos again", "Sent SOS and then SOS again.") == []


def test_a_sentence_kept_as_typed_keeps_the_heading_the_model_chose():
    ask = lambda p: reply([(1, "Told her I will chase the court.", "advice")])
    result = npr.proofread(["told her will chase up with court"], ask)
    assert result.items[0].as_typed and result.items[0].heading == "advice"


def test_tidy_sentence_adds_capital_and_full_stop_only():
    assert npr.tidy_sentence("asked why email") == "Asked why email."
    assert npr.tidy_sentence("sent to a@b.example") == "Sent to a@b.example."
    assert npr.tidy_sentence("Call 4.") == "Call 4."


def test_good_sentences_come_back_capitalised_and_stopped():
    ask = lambda p: reply([(1, "asked why his email was requested", "instructions")])
    assert npr.proofread(["asked why his email was requested"], ask).items[0].text == "Asked why his email was requested."


def test_attention_lines_point_at_sentences_without_changing_them():
    raw = "ANSWER\n1 | instructions | I am a bad mother.\n2 | instructions | He hit me.\nATTENTION 1 | writer runs themselves down\nEND"
    prompts = []

    def ask(prompt):
        prompts.append(prompt)
        return raw

    result = npr.proofread(["i am a bad mother", "he hit me"], ask, attention=True)
    assert result.attention == [(1, "writer runs themselves down")]
    assert [i.text for i in result.items] == ["I am a bad mother.", "He hit me."]
    assert "ATTENTION" in prompts[0]


def test_no_attention_asked_for_means_none_in_the_prompt():
    prompts = []
    npr.proofread(["he hit me"], lambda p: prompts.append(p) or reply([(1, "He hit me.", "instructions")]))
    assert "ATTENTION" not in prompts[0]


def test_ws_is_capitalised_straight_after_a_determiner_because_it_cannot_be_was_there():
    assert npr.sentence_violations("we would add her concerns to the ws", "We would add her concerns to the WS.") == []
    assert npr.sentence_violations("client signed the ws yesterday", "Client signed the WS yesterday.") == []


def test_ws_alone_is_still_not_an_acronym_because_it_may_be_a_typo_for_was():
    assert npr.sentence_violations("she ws told to call back", "She WS told to call back.")
    assert npr.sentence_violations("she ws told to call back", "She was told to call back.") == []


def test_ws_after_this_or_that_is_still_not_an_acronym_because_it_may_be_a_typo_for_was():
    assert npr.sentence_violations("that ws the last time she called", "That WS the last time she called.")
    assert npr.sentence_violations("this ws not agreed", "This WS not agreed.")
    assert npr.sentence_violations("that ws the last time she called", "That was the last time she called.") == []
