"""Fake provider endpoints. They record deliveries and never leave the process."""

from talos.models import ContentItem


class FakeRecipient:
    def __init__(self) -> None:
        self.received: list[tuple[ContentItem, ...]] = []

    def receive(self, items: tuple[ContentItem, ...]) -> None:
        self.received.append(items)
