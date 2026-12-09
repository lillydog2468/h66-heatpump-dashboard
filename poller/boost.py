"""Hot water boost is display-only.

TODO: a future boost would be a Hubitat switch watched by this Mac, and it
would need Keith's approval before any write exists. This function is the
disabled stub. It does not open a connection and it does not know how to
change a register. The proposed shape is described in the README under
"Planned: hot water boost", not in executable code.
"""

from __future__ import annotations


def hot_water_boost(*_args, **_kwargs) -> None:
    """Disabled. The poller cannot start or cancel a boost."""
    raise NotImplementedError(
        "Hot water boost is display-only. This poller is read-only and will not change settings."
    )
