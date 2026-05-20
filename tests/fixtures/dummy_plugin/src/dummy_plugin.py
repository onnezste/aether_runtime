"""Dummy in-process plugin used by L1 end-to-end tests."""


class DummyPlugin:
    name = "dummy-plugin"
    version = "0.1.0"

    def __init__(self) -> None:
        self.registered_with = None
        self.stored: list[str] = []

    def register(self, kernel) -> None:
        self.registered_with = kernel
        kernel.register_capability(
            "Memory",
            "1.0",
            self,
            provides=["store", "fetch"],
        )

    # Capability surface
    def store(self, item: str) -> None:
        self.stored.append(item)

    def fetch(self) -> list[str]:
        return list(self.stored)


def create_plugin() -> DummyPlugin:
    return DummyPlugin()
