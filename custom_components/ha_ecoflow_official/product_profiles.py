"""Product identification table. Product names must match register products.

Add a model and its SN prefixes here, then add the exact same model name to
the supported points' ``products`` lists in the source register table.
Regenerate registers_schema.py from that table.
"""

DEFAULT_PRODUCT = "PowerOcean"
OCEAN2_PRODUCTS = ("OCEAN 2", "Ocean2 Plus Single-Phase")

# One model may have multiple prefixes. The longest matching prefix wins.
PRODUCT_SN_PREFIXES: dict[str, tuple[str, ...]] = {
    "STREAM 3000": ("ES61",),
    "STREAM 5000": ("ES21",),
    "STREAM AC 5000": ("ES22",),
    "DELTA 3000 Gen4": ("D631",),
    "DELTA 3800 Gen4": ("D641",),
    "PowerOcean Single Phase": ("J32",),
    OCEAN2_PRODUCTS[0]: ("RE1",),
    OCEAN2_PRODUCTS[1]: ("RE4",),
}

# Products whose 32-bit UINT32/INT32/FLOAT registers use the low word first
# (CDAB) on reads. Writes stay big-endian for every product.
LOW_WORD_FIRST_PRODUCTS = frozenset({
    "PowerOcean",
    "PowerOcean Single Phase",
})


def product_from_serial(serial: str | None) -> str:
    """Resolve an SN using the product table, defaulting to PowerOcean."""
    normalized = (serial or "").strip().upper()
    product = DEFAULT_PRODUCT
    longest = 0
    for name, prefixes in PRODUCT_SN_PREFIXES.items():
        for prefix in prefixes:
            prefix = prefix.strip().upper()
            if prefix and len(prefix) > longest and normalized.startswith(prefix):
                product = name
                longest = len(prefix)
    return product