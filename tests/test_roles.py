import pytest

from app.services.audio.roles import DEFAULT_DELAY_MS, assign_roles, channel_delay


@pytest.mark.parametrize("prefs, roles", [
    ([], []),
    (["auto"], ["both"]),
    (["left"], ["left"]),
    (["auto", "auto"], ["left", "right"]),
    (["left", "auto"], ["left", "right"]),
    (["auto", "left"], ["right", "left"]),
    (["right", "auto"], ["right", "left"]),
    (["both", "auto"], ["both", "both"]),
    (["left", "left"], ["left", "left"]),
    (["auto", "auto", "auto"], ["both", "both", "both"]),
    (["left", "auto", "auto"], ["left", "both", "both"]),
])
def test_assign_roles(prefs, roles):
    assert assign_roles(prefs) == roles


def test_channel_delay_is_the_largest_request():
    assert channel_delay([]) == DEFAULT_DELAY_MS == 120
    assert channel_delay([None, None]) == 120
    assert channel_delay([80, None, 200]) == 200
