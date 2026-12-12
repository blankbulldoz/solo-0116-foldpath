from collections import OrderedDict
from dataclasses import asdict, dataclass
import uuid

from .model import Rejected

# 凭证独立于事件保留：即使流被缩容挤掉覆盖记录，凭证仍在同一进程可复核。
LIMIT = 64


@dataclass(frozen=True)
class CoverageSpan:
    coverage: int
    device: int | None
    inode: int | None
    at: int


@dataclass(frozen=True)
class HandoffVoucher:
    token: str
    instance: str
    root: str
    path: str
    revision: int
    old: CoverageSpan
    new: CoverageSpan
    lost_sequence: int
    opened_sequence: int
    uncovered: tuple[int, int]
    identity_restored: bool


class Vouchers:
    def __init__(self):
        self.by_token = OrderedDict()

    def issue(self, *, instance, root, path, revision, prior, identity, opened_at):
        token = uuid.uuid4().hex
        voucher = HandoffVoucher(
            token=token,
            instance=instance,
            root=root.name,
            path=str(path),
            revision=revision,
            old=CoverageSpan(prior['coverage'],
                             prior['identity'][0] if prior['identity'] else None,
                             prior['identity'][1] if prior['identity'] else None,
                             prior['lost_at']),
            new=CoverageSpan(root.coverage, identity[0], identity[1], opened_at),
            lost_sequence=prior['lost_at'],
            opened_sequence=opened_at,
            # 旧覆盖结束位置与新覆盖开始位置之间，无论目录是否原样移回，均为未覆盖区间。
            uncovered=(prior['lost_at'], opened_at),
            identity_restored=prior['identity'] == identity,
        )
        self.by_token[token] = voucher
        if len(self.by_token) > LIMIT:
            self.by_token.popitem(last=False)
        return voucher

    def fetch(self, token):
        if not isinstance(token, str) or not token:
            raise Rejected(400, '须提供交接凭证标识')
        voucher = self.by_token.get(token)
        if voucher is None:
            raise Rejected(404, '交接凭证不存在或已离开本进程')
        return asdict(voucher)

    def tokens(self):
        return tuple(self.by_token)
