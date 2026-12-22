import datetime as dt
from dataclasses import dataclass, field

@dataclass(frozen=True)
class LogEntry:
    week: dt.date | None
    day: dt.date | None
    kind: str
    rule: str
    passed: bool
    bias: str | None
    detail: str
    symbol: str = ''
    timeframe: str | None = None
    reason: str | None = None
    facts: dict = field(default_factory=dict)

@dataclass(frozen=True)
class Signal:
    symbol: str
    model: str
    entry: float
    stop: float
    target: float
    move_stop_r: float
    move_stop_price: float
    time: object
    log: list = field(default_factory=list)

    @property
    def frame(self) -> str:
        return self.model.split()[0].lower()

@dataclass(frozen=True)
class McAlert:
    symbol: str
    timeframe: str
    candle_time: object

@dataclass
class ScanResult:
    signals: list[Signal] = field(default_factory=list)
    log: list[LogEntry] = field(default_factory=list)
    alerts: list[McAlert] = field(default_factory=list)
