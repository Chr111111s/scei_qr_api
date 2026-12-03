from typing import Protocol


class Notifier(Protocol):
    enabled: bool

    async def send_incident_update(
        self,
        *,
        incident_id: int,
        message: str,
        tokens: list[str],
    ) -> None: ...
