import json
from pathlib import Path

import pytest

from oran_sas.server.config_manager import (
    FrequencyRangeConfig,
    PriorityFrequenciesConfig,
)
from oran_sas.server.messages import CBSD, SpectrumInquiry
from oran_sas.server.utils import CBSDState

# pylint: disable=consider-using-dict-items

CBSD_KEYS = ["40000000", "30000000", "20000000", "10000000"]
cbsds: dict[str, CBSD] = {}


def load_mock_response(filename: str):
    path = Path(__file__).parent / "mock_responses" / filename
    with path.open("r", encoding="utf8") as file:
        response = json.load(file)

    return response


response_full_cbrs = load_mock_response("spectrumInquiryResponse_full_cbrs.json")
response_no_center_channel = load_mock_response(
    "spectrumInquiryResponse_no_center_channel.json"
)
response_4_low_3_high = load_mock_response("spectrumInquiryResponse_4_low_3_high.json")


def reset():
    for key in CBSD_KEYS:
        cbsds[key] = CBSD({"cbsdSerialNumber": f"ZZ123456{key}"}, "RF_TEST_SERIAL")
        cbsds[key].cbsd_state = CBSDState.CBSD_STATE_REGISTERED


# ---------------------------------------------------------------------------
# Baseline: no priority frequencies (default center-biased scoring)
# ---------------------------------------------------------------------------


def test_full_spectrum_no_preferred():
    """
    Test full inquiry without preferred frequencies.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         |
    | -         | -         | -         | -         |           |           |           |

    Center-biased scoring peaks at 3620-3630, so all devices cluster around
    the center of the CBRS band. Devices with larger bandwidths expand outward
    from there to fill their required width.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    preferred_spectrum = None
    for key in cbsds:
        spectrum_inquiry.process_resp(
            cbsds[key], response_full_cbrs, preferred_spectrum, int(key)
        )

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3610000000,
        3650000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3610000000,
        3640000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3620000000,
        3640000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3620000000,
        3630000000,
    )


def test_no_center_channel_no_preferred():
    """
    Test inquiry response with missing center channel, without preferred frequencies.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         |
    | -         |           | -         | -         | -         | -         | -         |

    ch2 (3620-3630) is missing, splitting the band into two sides of the gap.
    Both sides have 7 channels, but the right side (ch3-ch7) scores slightly
    higher in center-biased scoring, so all devices land there.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    preferred_spectrum = None
    for key in cbsds:
        spectrum_inquiry.process_resp(
            cbsds[key], response_no_center_channel, preferred_spectrum, int(key)
        )

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3630000000,
        3670000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3630000000,
        3660000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3630000000,
        3650000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3630000000,
        3640000000,
    )


def test_4_low_3_high_no_preferred():
    """
    Test inquiry with 4 low channels and 3 high channels, without preferred frequencies.
    | 1         | 2         | 3         | 4         | gap           | 5         | 6         | 7         |
    | -         | -         | -         | -         |               | -         | -         | -         |

    40 MHz needs 4 channels, only the low block is wide enough (high block has 3).
    30, 20, 10 MHz pick the high block because it has higher default scores
    (closer to CBRS band center → higher priority in center-biased scoring).
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    preferred_spectrum = None
    for key in cbsds:
        spectrum_inquiry.process_resp(
            cbsds[key], response_4_low_3_high, preferred_spectrum, int(key)
        )

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3550000000,
        3590000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3670000000,
        3700000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3670000000,
        3690000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3670000000,
        3680000000,
    )


# ---------------------------------------------------------------------------
# Preferred only: single range
# ---------------------------------------------------------------------------


def test_full_spectrum_preferred_low():
    """
    Test full inquiry with preferred frequencies at 3570-3590.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         |
    |           |           | P         | P         |           |           |           |
    |           |           | -         | -         | -         | -         | -         |

    The +100 preferred bonus on ch3-ch4 overwhelms default scoring, pulling all
    devices toward that range. Wider devices include both preferred channels and
    expand upward. The 10 MHz device picks ch4 over ch3 because ch4 has a
    slightly higher combined score.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    preferred_spectrum = PriorityFrequenciesConfig(
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3570000000, high_frequency=3590000000)
        ]
    )
    pf_map = {cbsds[key].serial: preferred_spectrum for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3570000000,
        3610000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3570000000,
        3600000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3570000000,
        3590000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3580000000,
        3590000000,
    )


def test_no_center_channel_preferred_center():
    """
    Test inquiry with missing center channel and preferred frequencies at 3610-3630.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         |
    |           |           |           |           |           |           | P         | P         |           |
    |           |           |           | -         | -         | -         | -         |           |           |

    The +100 preferred bonus applies to ch7 (3610-3620), but ch8 (3620-3630) is
    missing from the response so its bonus goes unused. All devices include ch7
    to capture the bonus and expand downward since the gap at ch8 blocks
    rightward expansion.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    preferred_spectrum = PriorityFrequenciesConfig(
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3610000000, high_frequency=3630000000)
        ]
    )
    pf_map = {cbsds[key].serial: preferred_spectrum for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(
            cbsds[key], response_no_center_channel, pf_map, int(key)
        )

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3580000000,
        3620000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3590000000,
        3620000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3600000000,
        3620000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3610000000,
        3620000000,
    )


def test_4_low_3_high_preferred_low():
    """
    Test inquiry with 4 low 3 high channels and preferred frequency at 3570-3580.
    | 1         | 2         | 3         | 4         | gap           | 5         | 6         | 7         |
    |           |           | P         |           |               |           |           |           |
    | -         | -         | -         | -         |               |           |           |           |

    The +100 preferred bonus on ch3 makes the low block outscore the high
    block. All devices include ch3 and fill toward ch4. Wider devices extend
    further down toward ch1.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    preferred_spectrum = PriorityFrequenciesConfig(
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3570000000, high_frequency=3580000000)
        ]
    )
    pf_map = {cbsds[key].serial: preferred_spectrum for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(
            cbsds[key], response_4_low_3_high, pf_map, int(key)
        )

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3550000000,
        3590000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3560000000,
        3590000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3570000000,
        3590000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3570000000,
        3580000000,
    )


# ---------------------------------------------------------------------------
# Preferred only: multiple ranges
# ---------------------------------------------------------------------------


def test_multiple_preferred_picks_best_fit():
    """
    Test full with two preferred ranges far apart, CBSD picks the higher-scoring one.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         | 10        | 11        | 12        | 13        |
    |           | P         |           |           |           |           |           |           |           |           |           |           | P         |
    |           |           |           |           |           |           |           |           |           | -         | -         | -         | -         |

    Both ch2 and ch13 get the +100 preferred bonus, but ch13's surrounding
    channels have higher default scores (closer to band center). Windows near
    ch13 outscore windows near ch2, so all devices land there.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3560000000, high_frequency=3570000000),
            FrequencyRangeConfig(low_frequency=3670000000, high_frequency=3680000000),
        ]
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3640000000,
        3680000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3650000000,
        3680000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3660000000,
        3680000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3670000000,
        3680000000,
    )


def test_multiple_preferred_spans_both():
    """
    Test full with two preferred ranges close together, wider devices span both.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         |
    |           |           |           |           |           | P         |           | P         |           |
    |           |           |           |           |           | -         | -         | -         | -         |

    Both ch6 and ch8 get the +100 preferred bonus. 40 MHz and 30 MHz are wide
    enough to span both, collecting two bonuses. 20 MHz and 10 MHz can only
    reach one, they pick ch8 because it has a higher default score (closer to
    band center peak at 3620-3630).
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3600000000, high_frequency=3610000000),
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ]
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3600000000,
        3640000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3600000000,
        3630000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3620000000,
        3640000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3620000000,
        3630000000,
    )


def test_multiple_preferred_one_available():
    """
    Test no_center_channel with two preferred ranges but only one exists in the response.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         |
    |           |           |           |           |           |           | P         | P         |           |
    |           |           |           | -         | -         | -         | -         |           |           |

    ch8 (3620-3630) is preferred but missing from the response, so its +100
    bonus goes unused. ch7 (3610-3620) is the only available preferred channel.
    All devices include ch7 for the bonus and expand downward since the gap at
    ch8 blocks rightward expansion.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
            FrequencyRangeConfig(low_frequency=3610000000, high_frequency=3620000000),
        ]
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(
            cbsds[key], response_no_center_channel, pf_map, int(key)
        )

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3580000000,
        3620000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3590000000,
        3620000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3600000000,
        3620000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3610000000,
        3620000000,
    )


# ---------------------------------------------------------------------------
# Mandatory only
# ---------------------------------------------------------------------------


def test_mandatory_single_channel():
    """
    Test full with a single mandatory channel far from center, forces high-end allocation.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         | 10        | 11        | 12        | 13        | 14        |
    |           |           |           |           |           |           |           |           |           |           |           |           |           | M         |
    |           |           |           |           |           |           |           |           |           |           | -         | -         | -         | -         |

    Mandatory filter rejects any window not containing ch14 (3680-3690).
    Among valid windows, devices pick the highest-scoring one and expand
    downward toward the band center where default scores are higher.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3680000000, high_frequency=3690000000),
        ]
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3650000000,
        3690000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3660000000,
        3690000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3670000000,
        3690000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3680000000,
        3690000000,
    )


def test_mandatory_multiple_picks_at_least_one():
    """
    Test full with two mandatory channels far apart, window must contain at least one.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         | 10        | 11        | 12        | 13        |
    |           | M         |           |           |           |           |           |           |           |           |           |           | M         |
    |           |           |           |           |           |           |           |           |           | -         | -         | -         | -         |

    No window is wide enough to span both ch2 and ch13 (11 channels apart),
    so a window must contain at least one. Windows near ch13 outscore windows
    near ch2 because ch13's neighbors have higher default scores (closer to
    band center), so all devices land near ch13.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3560000000, high_frequency=3570000000),
            FrequencyRangeConfig(low_frequency=3670000000, high_frequency=3680000000),
        ]
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3640000000,
        3680000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3650000000,
        3680000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3660000000,
        3680000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3670000000,
        3680000000,
    )


def test_mandatory_not_in_response():
    """
    Test no_center_channel with mandatory channel that is missing from the response.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         |
    |           |           |           |           |           |           |           | M         |           |
    |           |           |           |           |           |           |           |           |           |

    Mandatory requires ch8 (3620-3630), but it's missing from the available
    spectrum. No window can satisfy the mandatory filter, so all devices raise
    "No channel found".
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ]
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        with pytest.raises(Exception, match="No .* channel available"):
            spectrum_inquiry.process_resp(
                cbsds[key], response_no_center_channel, pf_map, int(key)
            )


# ---------------------------------------------------------------------------
# Mandatory + Preferred combined
# ---------------------------------------------------------------------------


def test_mandatory_and_preferred_different_ranges():
    """
    Test full with mandatory and preferred far apart, mandatory wins, preferred ignored.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         | 10        | 11        | 12        | 13        |
    |           | P         |           |           |           |           |           |           |           |           |           |           | M         |
    |           |           |           |           |           |           |           |           |           | -         | -         | -         | -         |

    Mandatory filter keeps only windows containing ch13. All valid windows are
    far from ch2, so the preferred +100 bonus on ch2 is never reachable.
    Result is identical to mandatory-only at ch13.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3670000000, high_frequency=3680000000),
        ],
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3560000000, high_frequency=3570000000),
        ],
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3640000000,
        3680000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3650000000,
        3680000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3660000000,
        3680000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3670000000,
        3680000000,
    )


def test_mandatory_and_preferred_overlap():
    """
    Test full with overlapping mandatory and preferred, combined score shifts window.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         |
    |           |           |           |           |           | P         | MP        | P         |           |
    |           |           |           |           |           | -         | -         | -         | -         |

    Mandatory filter keeps only windows containing ch7 (3610-3620). The +100
    preferred bonus on ch6-ch8 makes windows that include more preferred channels
    score higher, pulling the allocation left toward ch6. Without preferred, the
    40 MHz window would be ch7-ch10; with it, it shifts to ch6-ch9.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3610000000, high_frequency=3620000000),
        ],
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3600000000, high_frequency=3630000000),
        ],
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3600000000,
        3640000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3600000000,
        3630000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3610000000,
        3630000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3610000000,
        3620000000,
    )


def test_4_low_3_high_mandatory_and_preferred():
    """
    Test 4 low 3 high with mandatory in high block and preferred in low block.
    | 1         | 2         | 3         | 4         | gap           | 5         | 6         | 7         |
    | P         | P         | P         | P         |               | M         | M         | M         |
    |           |           |           |           |               | -         | -         | -         |

    Mandatory filter requires a channel in 3670-3700 (ch5-ch7). No low-block
    window can reach those frequencies, so all low-block windows are rejected —
    the preferred bonus on ch1-ch4 is irrelevant. Only the high block survives.
    40 MHz can't fit (high block is only 30 MHz wide) and raises "No channel
    found". 30, 20, 10 MHz fit in the high block.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3670000000, high_frequency=3700000000),
        ],
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3550000000, high_frequency=3590000000),
        ],
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}

    with pytest.raises(Exception, match="No .* channel available"):
        spectrum_inquiry.process_resp(
            cbsds["40000000"], response_4_low_3_high, pf_map, 40000000
        )

    for key in ["30000000", "20000000", "10000000"]:
        spectrum_inquiry.process_resp(
            cbsds[key], response_4_low_3_high, pf_map, int(key)
        )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3670000000,
        3700000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3670000000,
        3690000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3670000000,
        3680000000,
    )


def test_mandatory_unavailable_preferred_available():
    """
    Test no_center_channel with mandatory missing and preferred available, no grant possible.
    | 1         | 2         | 3         | 4         | 5         | 6         | 7         | 8         | 9         |
    | P         | P         | P         | P         |           |           |           | M         |           |
    | -         | -         | -         | -         | -         | -         | -         |           | -         |

    Mandatory requires ch8 (3620-3630), but it's missing from the available
    spectrum. Even though preferred channels (ch1-ch4) are available, preferred
    alone cannot satisfy a grant when mandatory channels exist. All devices
    raise "No channel found".
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ],
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3550000000, high_frequency=3590000000),
        ],
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        with pytest.raises(Exception, match="No .* channel available"):
            spectrum_inquiry.process_resp(
                cbsds[key], response_no_center_channel, pf_map, int(key)
            )


# ---------------------------------------------------------------------------
# Blacklisted frequencies (local exclusion, never sent to the SAS)
# ---------------------------------------------------------------------------


def test_blacklist_center_channel():
    """
    Test full with the center channel blacklisted, forcing allocation just above it.
    | 1         | ... | 7         | 8         | 9         | 10        | 11        | ... |
    |           |     | B         |           |           |           |           |     |
    |           |     |           | -         | -         | -         | -         |     |

    ch8 (3620-3630, index 7) is the default scoring peak. Blacklisting it removes
    it from the candidate pool and splits the band, so every device starts at
    index 8 (3630-3640) and expands upward.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        blacklisted_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ]
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3630000000,
        3670000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3630000000,
        3660000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3630000000,
        3650000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3630000000,
        3640000000,
    )


def test_blacklist_with_mandatory():
    """
    Test full with a mandatory center channel and its lower neighbor blacklisted.
    | 1         | ... | 6         | 7         | 8         | 9         | 10        | ... |
    |           |     | B         | M         |           |           |           |     |
    |           |     |           | -         | -         | -         | -         |     |

    Mandatory requires index 7 (3620-3630); blacklisting index 6 (3610-3620)
    removes the channel just below it. Without the blacklist, wider windows would
    expand downward across index 6; with it, every device is pinned to start at
    index 7 and expand upward.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ],
        blacklisted_frequencies=[
            FrequencyRangeConfig(low_frequency=3610000000, high_frequency=3620000000),
        ],
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (
        cbsds["40000000"].low_frequency,
        cbsds["40000000"].high_frequency,
    ) == (
        3620000000,
        3660000000,
    )

    assert (
        cbsds["30000000"].low_frequency,
        cbsds["30000000"].high_frequency,
    ) == (
        3620000000,
        3650000000,
    )

    assert (
        cbsds["20000000"].low_frequency,
        cbsds["20000000"].high_frequency,
    ) == (
        3620000000,
        3640000000,
    )

    assert (
        cbsds["10000000"].low_frequency,
        cbsds["10000000"].high_frequency,
    ) == (
        3620000000,
        3630000000,
    )


def test_blacklist_entire_band_no_grant():
    """
    Test full with the entire CBRS band blacklisted, no grant possible.

    Blacklisting 3550-3700 MHz empties the candidate pool for every block, so no
    window can be formed and all devices raise "No channel found".
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        blacklisted_frequencies=[
            FrequencyRangeConfig(low_frequency=3550000000, high_frequency=3700000000),
        ]
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        with pytest.raises(Exception, match="No .* channel available"):
            spectrum_inquiry.process_resp(
                cbsds[key], response_full_cbrs, pf_map, int(key)
            )


# ---------------------------------------------------------------------------
# Blacklist combined with preferred / mandatory
# ---------------------------------------------------------------------------


def test_blacklist_and_preferred():
    """
    Test full with the upper band blacklisted and a low channel preferred.
    | 1 | 2 | 3 | 4 | 5  ...  15 |
    |   | P |   |   | B  ...  B   |

    Blacklisting 3590-3700 (indexes 4-14) leaves only the low block (indexes
    0-3). The +100 preferred bonus on index 1 (3560-3570) then pulls every
    window toward that channel within what's left.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3560000000, high_frequency=3570000000),
        ],
        blacklisted_frequencies=[
            FrequencyRangeConfig(low_frequency=3590000000, high_frequency=3700000000),
        ],
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (cbsds["40000000"].low_frequency, cbsds["40000000"].high_frequency) == (
        3550000000,
        3590000000,
    )
    assert (cbsds["30000000"].low_frequency, cbsds["30000000"].high_frequency) == (
        3560000000,
        3590000000,
    )
    assert (cbsds["20000000"].low_frequency, cbsds["20000000"].high_frequency) == (
        3560000000,
        3580000000,
    )
    assert (cbsds["10000000"].low_frequency, cbsds["10000000"].high_frequency) == (
        3560000000,
        3570000000,
    )


def test_blacklist_and_mandatory_and_preferred():
    """
    Test full with all three: mandatory center, preferred upper neighbor, lower
    neighbor blacklisted.
    | ... | 6 | 7 | 8 | 9 | 10 | ... |
    | ... | B | M | P |   |    | ... |

    Mandatory requires index 7 (3620-3630); blacklisting index 6 (3610-3620)
    stops any window from expanding below it; the +100 preferred bonus on
    index 8 (3630-3640) pulls windows upward. Every device starts at 3620.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ],
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3630000000, high_frequency=3640000000),
        ],
        blacklisted_frequencies=[
            FrequencyRangeConfig(low_frequency=3610000000, high_frequency=3620000000),
        ],
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    assert (cbsds["40000000"].low_frequency, cbsds["40000000"].high_frequency) == (
        3620000000,
        3660000000,
    )
    assert (cbsds["30000000"].low_frequency, cbsds["30000000"].high_frequency) == (
        3620000000,
        3650000000,
    )
    assert (cbsds["20000000"].low_frequency, cbsds["20000000"].high_frequency) == (
        3620000000,
        3640000000,
    )
    assert (cbsds["10000000"].low_frequency, cbsds["10000000"].high_frequency) == (
        3620000000,
        3630000000,
    )


def test_mandatory_channel_blacklisted_no_grant():
    """
    Test conflict: the same channel is both mandatory and blacklisted.

    Index 7 (3620-3630) is required (mandatory) but also blacklisted. Blacklist
    removes it from the pool, so no window can ever contain the required channel,
    and no grant is possible for any device.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        mandatory_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ],
        blacklisted_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ],
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        with pytest.raises(Exception, match="No .* channel available"):
            spectrum_inquiry.process_resp(
                cbsds[key], response_full_cbrs, pf_map, int(key)
            )


def test_preferred_channel_blacklisted_blacklist_wins():
    """
    Test conflict: the same channel is both preferred and blacklisted.

    Index 7 (3620-3630) is preferred but also blacklisted. Blacklist wins: the
    channel is removed from the pool, its +100 bonus never applies, and selection
    falls back to default scoring on the remaining channels (starting at 3630).
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        preferred_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ],
        blacklisted_frequencies=[
            FrequencyRangeConfig(low_frequency=3620000000, high_frequency=3630000000),
        ],
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}
    for key in cbsds:
        spectrum_inquiry.process_resp(cbsds[key], response_full_cbrs, pf_map, int(key))

    for cbsd in cbsds.values():
        assert cbsd.cbsd_state == CBSDState.CBSD_STATE_SPECTRUM_INQUIRED

    # Nothing lands on the blacklisted-but-preferred channel (3620-3630).
    for cbsd in cbsds.values():
        assert not (cbsd.low_frequency <= 3620000000 < cbsd.high_frequency), (
            "selection must avoid the blacklisted channel"
        )

    assert (cbsds["10000000"].low_frequency, cbsds["10000000"].high_frequency) == (
        3630000000,
        3640000000,
    )
    assert (cbsds["20000000"].low_frequency, cbsds["20000000"].high_frequency) == (
        3630000000,
        3650000000,
    )


def test_blacklist_two_ranges_leaves_middle_window():
    """
    Test the real operator case: blacklist channels 1-4 and 7-15, leaving only
    channels 5-6 (3590-3610 = 20 MHz) open.

    A grant must be a single contiguous block, so only widths that fit in the
    20 MHz gap succeed: 10 MHz picks the higher channel (3600-3610), 20 MHz
    takes both (3590-3610), and anything wider has no window.
    """
    reset()
    spectrum_inquiry = SpectrumInquiry()
    priority = PriorityFrequenciesConfig(
        blacklisted_frequencies=[
            FrequencyRangeConfig(low_frequency=3550000000, high_frequency=3590000000),
            FrequencyRangeConfig(low_frequency=3610000000, high_frequency=3700000000),
        ]
    )
    pf_map = {cbsds[key].serial: priority for key in cbsds}

    # 20 MHz fits both open channels; 10 MHz takes the higher one.
    spectrum_inquiry.process_resp(
        cbsds["20000000"], response_full_cbrs, pf_map, 20000000
    )
    assert (cbsds["20000000"].low_frequency, cbsds["20000000"].high_frequency) == (
        3590000000,
        3610000000,
    )
    spectrum_inquiry.process_resp(
        cbsds["10000000"], response_full_cbrs, pf_map, 10000000
    )
    assert (cbsds["10000000"].low_frequency, cbsds["10000000"].high_frequency) == (
        3600000000,
        3610000000,
    )

    # 30 and 40 MHz cannot fit in the 20 MHz gap -> no grant.
    for bw in (30000000, 40000000):
        with pytest.raises(Exception, match="No .* channel available"):
            spectrum_inquiry.process_resp(
                cbsds[str(bw)], response_full_cbrs, pf_map, bw
            )
