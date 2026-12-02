"""Barcode -> product name lookup via Open Food Facts (free, no key)."""
import logging

import requests

log = logging.getLogger(__name__)

OFF_URL = "https://world.openfoodfacts.org/api/v2/product/{}.json"
FIELDS = "product_name,brands,image_front_small_url,categories_tags"
USER_AGENT = "FreezeTag/1.0 (home freezer inventory)"


def lookup_barcode(barcode, timeout=4):
    """Return {'name', 'brand', 'image_url'} or None if unknown/unreachable."""
    try:
        r = requests.get(
            OFF_URL.format(barcode),
            params={"fields": FIELDS},
            headers={"User-Agent": USER_AGENT},
            timeout=timeout,
        )
        if r.status_code != 200:
            return None
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        log.warning("Barcode lookup failed for %s: %s", barcode, e)
        return None
    if data.get("status") != 1:
        return None
    p = data.get("product") or {}
    name = (p.get("product_name") or "").strip()
    if not name:
        return None
    brand = (p.get("brands") or "").split(",")[0].strip() or None
    return {"name": name, "brand": brand, "image_url": p.get("image_front_small_url")}
