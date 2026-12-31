"""Execution boundary. Not implemented. Long only: there is deliberately no method that can open a short."""

from typing import Protocol


class Broker(Protocol):
    def buy_at_open(self, symbol: str, shares: int) -> float:
        """Buy in the opening auction and return the fill price."""

    def sell_at_open(self, symbol: str, shares: int) -> float:
        """Sell shares already held, in the opening auction, and return the fill price."""

    def sell_at_close(self, symbol: str, shares: int) -> float:
        """Sell shares already held, in the closing auction, and return the fill price."""

    def shares_held(self, symbol: str) -> int:
        """Shares held now. Check this before every sale, so that a sale can never exceed the holding."""
