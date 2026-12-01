"""Boolean strings never silently turn ambiguous action flags into writes."""

import pytest

from src.tools._arguments import boolean_argument


@pytest.mark.parametrize("value", [False, None, 0, 0.0, "false", " False ", "0", "no", "OFF"])
def test_false_values(value):
    assert boolean_argument(value, field="flag") is False


@pytest.mark.parametrize("value", [True, 1, 1.0, "true", " True ", "1", "yes", "ON"])
def test_true_values(value):
    assert boolean_argument(value, field="flag") is True


@pytest.mark.parametrize("value", ["", "maybe", "flase", 2, -1, [], {}, float("nan")])
def test_ambiguous_values_are_errors(value):
    with pytest.raises(ValueError, match="dry_run must be a boolean"):
        boolean_argument(value, field="dry_run")
