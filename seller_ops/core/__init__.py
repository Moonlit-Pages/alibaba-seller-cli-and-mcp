"""Shared seller-ops storage, errors, and idempotency primitives."""

from seller_ops.service import OpsError
from seller_ops.store import Store

__all__ = ["OpsError", "Store"]
