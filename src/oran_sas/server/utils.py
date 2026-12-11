from __future__ import annotations

from enum import Enum


class classproperty:
    """Call the getter with the owning class on class or instance access."""

    def __init__(self, fget):
        self.fget = fget

    def __get__(self, instance, owner):
        return self.fget(owner)


class AuthenticatedState(Enum):
    UNAUTHENTICATED = 0
    AUTHENTICATED = 1


class RegistrationState(Enum):
    UNREGISTERED = 0
    REGISTERED = 1


class GrantState(Enum):
    IDLE = 0
    GRANTED = 1
    AUTHORIZED = 2


class CBSDState(Enum):
    CBSD_STATE_UNSPECIFIED = 0
    CBSD_STATE_UNREGISTERED = 1
    CBSD_STATE_SIGNED = 2
    CBSD_STATE_REGISTERED = 3
    CBSD_STATE_SPECTRUM_INQUIRED = 4
    CBSD_STATE_GRANTED = 5
    CBSD_STATE_AUTHORIZED = 6
    CBSD_STATE_DEREGISTERING = 7
    CBSD_STATE_RELINQUISHING = 8
    CBSD_STATE_STOPPED = 9

    def __ge__(self, other):
        return self.value >= other.value

    def __le__(self, other):
        return self.value <= other.value

    def __lt__(self, other):
        return self.value < other.value

    def __gt__(self, other):
        return self.value > other.value


def without_keys(_dict, *keys):
    return (
        {k: v for k, v in _dict.items() if k not in keys},
        {k: v for k, v in _dict.items() if k in keys},
    )
