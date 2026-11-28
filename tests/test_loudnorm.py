"""loudnorm audio chain fragment for both encode outputs."""
import clipapp as core


def test_loudnorm_chain_on():
    assert core.loudnorm_chain(True, True) == ",loudnorm=I=-14:TP=-1.5:LRA=11"


def test_loudnorm_chain_off():
    assert core.loudnorm_chain(False, True) == ""


def test_filter_16_9_includes_loudnorm():
    fc = core._filter_16_9([(1.0, 2.0)], True)
    assert "loudnorm=I=-14:TP=-1.5:LRA=11" in fc


def test_filter_16_9_without_loudnorm():
    fc = core._filter_16_9([(1.0, 2.0)], False)
    assert "loudnorm" not in fc
