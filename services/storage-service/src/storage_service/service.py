from kavach_shared.bus import Bus
from kavach_shared.schemas import Topics

from .track_history import TrackHistory


class StorageService:
    """Persists every fused track update and every operator-facing event."""

    def __init__(self, bus: Bus, history: TrackHistory):
        self.bus, self.history = bus, history

    def start(self) -> None:
        self.bus.subscribe(Topics.TRACK_UPDATED, lambda s, m: self.history.record(m))
        self.bus.subscribe(Topics.EVENT, lambda s, m: self.history.record_event(m))
