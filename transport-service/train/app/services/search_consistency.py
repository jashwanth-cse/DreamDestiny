"""Bounded recovery for incomplete train-search provider responses.

Only exact-segment availability responses may add a missing class. This module
never invents a train, station, fare, class, or seat count.
"""

from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

AvailabilityLookup = Callable[..., Dict[str, Any]]
_SEAT_STATUS = re.compile(r"^(?:AVL|RAC)\s+\d+$", re.IGNORECASE)
_MAX_TRAINS = 3
_MAX_WORKERS = 2
_AC_CLASSES = ("3A", "2A")


def recover_missing_classes(
    trains: List[Dict[str, Any]],
    *,
    date: str,
    quota: str,
    requested_class: Optional[str],
    lookup: AvailabilityLookup,
) -> None:
    """Add only AC classes confirmed bookable for the queried segment.

    A requested class is checked even if it is absent from the cached class
    list. For an unfiltered search, only a suspicious single-class result is
    probed. The bounded probe avoids fan-out on ordinary multi-class results.
    """
    work: List[Tuple[Dict[str, Any], str]] = []
    for train in trains[:_MAX_TRAINS]:
        present = {str(c.get("travel_class", "")).upper() for c in train["classes"]}
        candidates = (requested_class.upper(),) if requested_class else _AC_CLASSES
        if not requested_class and len(present) != 1:
            continue
        for travel_class in candidates:
            if travel_class not in present:
                work.append((train, travel_class))

    if not work:
        return

    def verify(item: Tuple[Dict[str, Any], str]) -> Tuple[Dict[str, Any], str, Dict[str, Any]]:
        train, travel_class = item
        response = lookup(
            train_no=train["train_number"],
            source=train["from"]["code"],
            destination=train["to"]["code"],
            travel_class=travel_class,
            date=date,
            quota=quota,
        )
        return train, travel_class, response

    with ThreadPoolExecutor(max_workers=_MAX_WORKERS) as executor:
        futures = [executor.submit(verify, item) for item in work]
        for future in as_completed(futures):
            try:
                train, travel_class, response = future.result()
                data = response.get("data") if response.get("success") is True else None
                if not isinstance(data, dict):
                    continue
                availability = str(data.get("availability") or "").strip().upper()
                if (
                    str(data.get("train_number")) != train["train_number"]
                    or str(data.get("travel_class", "")).upper() != travel_class
                    or str(data.get("quota", "")).upper() != quota.upper()
                    or data.get("booking_enabled") is not True
                    or not _SEAT_STATUS.fullmatch(availability)
                    or not isinstance(data.get("fare"), (int, float))
                    or isinstance(data.get("fare"), bool)
                    or data["fare"] <= 0
                ):
                    continue
                train["classes"].append({
                    "travel_class": travel_class,
                    "fare": int(data["fare"]),
                    "availability": availability,
                    "prediction": int(data.get("prediction") or 0),
                    "bookable": True,
                    "availability_source": "live",
                })
            except Exception as exc:
                logger.warning("Missing-class verification failed: %s", type(exc).__name__)
