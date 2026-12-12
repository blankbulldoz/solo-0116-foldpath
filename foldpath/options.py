from dataclasses import asdict, dataclass, field

from .model import Rejected


@dataclass(frozen=True)
class Policy:
    pair_ms: int = 180
    retention: int = 1024
    hide_dot: bool = False
    root_retention: dict = field(default_factory=dict)

    @classmethod
    def parse(cls, raw):
        required = {'pair_ms', 'retention', 'hide_dot'}
        if not isinstance(raw, dict) or not required <= set(raw) or set(raw) - required - {'root_retention'}:
            raise Rejected(400, '策略必须完整声明等待窗、保留条数和隐藏名处理')
        if type(raw['pair_ms']) is not int or not 20 <= raw['pair_ms'] <= 2000:
            raise Rejected(400, '等待窗须为 20 至 2000 毫秒')
        if type(raw['retention']) is not int or not 16 <= raw['retention'] <= 8192:
            raise Rejected(400, '保留条数须为 16 至 8192')
        if type(raw['hide_dot']) is not bool:
            raise Rejected(400, '隐藏名设置须为布尔值')
        promises = raw.get('root_retention', {})
        if not isinstance(promises, dict):
            raise Rejected(400, '目录保留承诺须为按根名给出的对象')
        for name, count in promises.items():
            if not isinstance(name, str) or not name:
                raise Rejected(400, '目录保留承诺须使用根名字符串')
            if type(count) is not int or not 16 <= count <= 8192:
                raise Rejected(400, '目录保留条数须为 16 至 8192')
        return cls(raw['pair_ms'], raw['retention'], raw['hide_dot'], dict(promises))

    def view(self):
        return asdict(self)
