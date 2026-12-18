from call_service.language import pick_tts_language, split_sentences


def test_pick_tts_language():
    assert pick_tts_language("Kal 3 baje free hai") == "en-IN"
    assert pick_tts_language("कल 3 बजे free है") == "hi-IN"
    assert pick_tts_language("Tuesday at 3") == "en-IN"


def test_split_sentences():
    done, rest = split_sentences("Sure. कल 3 बजे ठीक है। And")
    assert done == ["Sure.", "कल 3 बजे ठीक है।"]
    assert rest == " And"


def test_split_keeps_decimals_and_times_together():
    done, rest = split_sentences("It costs 2.5 lakh")
    assert done == [] and rest == "It costs 2.5 lakh"
