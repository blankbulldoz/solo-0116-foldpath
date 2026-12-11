from dataclasses import asdict, dataclass

from .model import Rejected

@dataclass(frozen=True)
class Policy:
    pair_ms: int = 180
    retention: int = 1024
    hide_dot: bool = False

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict) or set(raw) != set(asdict(cls())):
            raise Rejected(400, '策略必须完整声明等待窗、保留条数和隐藏名处理')
        if type(raw['pair_ms']) is not int or not 20 <= raw['pair_ms'] <= 2000:
            raise Rejected(400, '等待窗须为 20 至 2000 毫秒')
        if type(raw['retention']) is not int or not 16 <= raw['retention'] <= 8192:
            raise Rejected(400, '保留条数须为 16 至 8192')
        if type(raw['hide_dot']) is not bool:
            raise Rejected(400, '隐藏名设置须为布尔值')
        return cls(**raw)
