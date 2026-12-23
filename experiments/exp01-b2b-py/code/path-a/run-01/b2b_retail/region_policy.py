"""Single authority for regional scope and region-boundary rules.

Every operation that has to honour a region boundary asks this module: store/DC
routing and fair-share restriction (``dc_in_scope``), the same-region guard of
inter-DC transfers (``ensure_same_region``) and the must-cross-a-region guard of
inter-region transfers (``ensure_cross_region``).
"""

from __future__ import annotations

from .errors import (
    cross_region_dc_transfer,
    cross_region_store_dc,
    same_region_transfer,
)
from .master_data import DistributionCenter, Store


def dc_in_scope(
    store: Store, dc: DistributionCenter, allow_cross_region: bool
) -> bool:
    """Return whether ``dc`` may serve ``store`` under the regional rules.

    A store without an assigned region stays unrestricted (backward compatible),
    and ``allow_cross_region`` lifts the restriction for one request.
    """
    if allow_cross_region or store.region is None:
        return True
    return store.region == dc.region


def ensure_dc_in_scope(
    store: Store, dc: DistributionCenter, allow_cross_region: bool
) -> None:
    """Reject a DC outside an assigned store region unless crossing is allowed."""
    store_region = store.region
    if store_region is None or dc_in_scope(store, dc, allow_cross_region):
        return
    raise cross_region_store_dc(store.store_id, dc.dc_id, store_region, dc.region)


def ensure_same_region(
    from_dc: DistributionCenter, to_dc: DistributionCenter
) -> None:
    """Reject an inter-DC transfer whose DCs sit in different regions."""
    if from_dc.region != to_dc.region:
        raise cross_region_dc_transfer(
            from_dc.dc_id, to_dc.dc_id, from_dc.region, to_dc.region
        )


def ensure_cross_region(
    from_dc: DistributionCenter, to_dc: DistributionCenter
) -> None:
    """Reject an inter-region transfer whose DCs share one region."""
    if from_dc.region == to_dc.region:
        raise same_region_transfer(from_dc.dc_id, to_dc.dc_id, from_dc.region)
