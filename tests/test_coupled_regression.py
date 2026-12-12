"""三者耦合回归：移动、保留缩容与目录重接在同一段流量里互相穿插。

原有 ``examples.workflows`` 让 move、feed、reattach 各自独占一个服务实例，
任何一项单独通过都不能证明三者叠在一起时发出的成功回执仍然可信。本模块
只通过真实 HTTP 入口和真实文件系统动作复现耦合，并刻意让大量事件在保留
窗内被淘汰，使"最后状态正确"无法掩盖过程中的错误归属。

关键约束：

* 先发出真实移动的移出半边，让它停在等待窗里；另一个从未失联的根也留
  一条单边，用来证明失联只结清受影响根；
* 趁半边尚未结清，用 80 次写入填满 32 条保留，使读者保存的位置过期；
* 在单边入槽后才在线缩短等待窗，既有截止时间不得被后来的策略改写；
* 待定目录离开后，分别用"原目录回来"和"新目录取代"两种身份结束；
* 旧覆盖上已交付成功回执的数据，不得在新覆盖下被当作新写入；
* 反序工况（先结清移动再断开）必须能辨出移动与旧数据的前后归属；
* 原进程上的旁路写入与连续读取在整段过程中持续交付，每一阶段都断言未停。

测试在 ``unittest`` 下运行，不依赖容器：直接启动 ``python -m foldpath``
子进程，和容器内是同一入口。连续 10 轮整体以 45 秒为硬上限。
"""

from __future__ import annotations

import threading
import time
import unittest

from .service import FlowReader, RegressionFailure, Service, edges

# 80 次写入填满 32 条保留，开头的记录会被挤出读取窗口。
FILLER_WRITES = 80
RETENTION = 32
ROUND_REPEATS = 10
ROUND_BUDGET_SECONDS = 45.0

# 先留下半边、趁等待时让读者过期的长窗；"先结清再断开"的短窗。
HOLD_MS = 2000
SETTLE_MS = 250

# 填充节奏让连续读者跟得上；旁路节奏更慢，便于稳定核对保留线边界。
# 两者都明显慢于 32 条保留窗被挤出的速度，避免测试自身把读者挤出保留区。
FILL_PACE = .004
BYPASS_PACE = .012

MOVE_NAME = '待移样本'
HOLD_NAME = '旁根样本'
PAIR_NAME = '成对样本'
MOVE_PAIR_NAME = '双端样本'
NEW_NAME = '新覆盖-0'
OLD_NAMES = [f'旧覆盖-{index}' for index in range(3)]
BYPASS_PREFIX = '旁路-'


def writes_to(ledger, root, coverage, name):
    """所有把指定端点作为 before 或 after 交付的记录。"""
    return [item for item in ledger
            for edge in edges(item.change)
            if (edge['root'], edge['coverage'], edge['name']) == (root, coverage, name)]


def of_kind(ledger, kind):
    return [item for item in ledger if item.change['kind'] == kind]


def _attached(desk, name):
    return next(item for item in desk['roots'] if item['name'] == name)['attached']


def one(ledger, kind, **match):
    found = of_kind(ledger, kind)
    if match:
        found = [item for item in found
                 if all(item.change.get(key) == value for key, value in match.items())]
    if len(found) != 1:
        nearby = [(item.sequence, item.change['kind']) for item in ledger
                  if item.change['kind'] in {'move', 'moved_out', 'moved_in',
                                             'coverage_lost', 'coverage_opened'}]
        raise RegressionFailure(
            f'期望恰好一条 {kind} {match}，实际 {len(found)} 条；'
            f'账本共 {len(ledger)} 条，边界记录 {nearby}')
    return found[0]


class BypassWriter:
    """在原进程上持续写入旁路普通文件；读取由连续读者完成。"""

    def __init__(self, service):
        self.service = service
        self.pace = BYPASS_PACE
        self.names = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name='bypass-writer', daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=5)

    def _loop(self):
        index = 0
        while not self._stop.is_set():
            name = f'{BYPASS_PREFIX}{index:04d}'
            (self.service.base / 'press' / name).write_bytes(f'bypass-{index}'.encode())
            with self._lock:
                self.names.append(name)
            index += 1
            self._stop.wait(self.pace)

    def last(self):
        with self._lock:
            return self.names[-1] if self.names else None


class CoupledRegression(unittest.TestCase):
    """两种目录身份 × 两种工序，共四个入口。"""

    def exercise(self, *, settle_first, identity):
        started = time.monotonic()
        with Service() as service:
            reader = FlowReader(service)
            writer = BypassWriter(service)
            reader.start()
            writer.start()
            try:
                self._scenario(service, reader, writer,
                               settle_first=settle_first, identity=identity)
            finally:
                writer.stop()
                reader.stop()
            self.assertIsNone(reader.error, f'连续读者异常：{reader.error}')
            self.assertTrue(reader.expiries == [],
                            f'连续读者不应过期：{reader.expiries[:1]}')
        self.assertLess(time.monotonic() - started, ROUND_BUDGET_SECONDS,
                        '单轮超出时间预算')

    # ------------------------------------------------------------------
    # 场景
    # ------------------------------------------------------------------

    def _scenario(self, service, reader, writer, *, settle_first, identity):
        initial = service.desk()
        instance = initial['instance']
        process = initial['process']
        pair_ms = SETTLE_MS if settle_first else HOLD_MS
        revision = service.publish(expected=1, pair_ms=pair_ms, retention=RETENTION)
        self.assertEqual(revision['revision'], 2)
        self.assertEqual(revision['policy']['retention'], RETENTION)
        original = service.root('reserve')
        self.assertEqual(original['coverage'], 1)

        # 1) 先交付一条真正的双端移动（两个根都被观察），确认移动语义本身
        #    在耦合场景中完整：一条记录、两端各带自己的覆盖号。
        service.write('intake', MOVE_PAIR_NAME, b'paired-move')
        service.move('intake', 'press', MOVE_PAIR_NAME)
        if not reader.wait(lambda: any(
                item.change['kind'] == 'move'
                and item.change['after']['name'] == MOVE_PAIR_NAME
                for item in reader.snapshot()), timeout=5):
            raise RegressionFailure('双端移动未交付')
        paired_move = next(item for item in reader.snapshot()
                           if item.change['kind'] == 'move'
                           and item.change['after']['name'] == MOVE_PAIR_NAME)
        self.assertEqual(paired_move.change['before'],
                         {'root': 'intake', 'coverage': 1, 'name': MOVE_PAIR_NAME})
        self.assertEqual(paired_move.change['after'],
                         {'root': 'press', 'coverage': 1, 'name': MOVE_PAIR_NAME})
        self.assertEqual(paired_move.change['revision'], 2)

        # 1b) 真实移动先留下单边：reserve -> 未监听的 transit。
        service.write('reserve', MOVE_NAME, b'move-payload')
        service.move('reserve', 'transit', MOVE_NAME)
        # 另一个根也留一条移出单边，用于证明失联只结清受影响根。
        service.write('press', HOLD_NAME, b'press-half')
        service.move('press', 'transit', HOLD_NAME)
        pending = service.wait(lambda desk: desk['capture']['pending'] == 2,
                               what='两个根上的真实移动单边')['capture']['pending']
        self.assertEqual(pending, 2)

        # 登记一个当前仍然有效的读者位置，稍后它会过期。
        stale_at = service.desk()['head']
        status, live = service.call(f'/v1/feed?after={stale_at}')
        self.assertEqual(status, 200, f'读者位置 {stale_at} 一开始就不可用：{live}')
        self.assertEqual(live['instance'], instance)
        self.assertGreaterEqual(stale_at, live['first'] - 1)
        self._bypass_progress(reader, '移动单边待定')

        # 2) 趁它还在等，用 80 次写入填满 32 条保留。
        # 以 head + pending 计已摄取记录数：待定半边尚未交付时 head 不前进。
        for index in range(FILLER_WRITES):
            service.write('press', f'填充-{index:03d}', f'filler-{index:03d}'.encode())
            time.sleep(FILL_PACE)
        filled = service.wait(
            lambda desk: desk['head'] + desk['capture']['pending'] >= stale_at + FILLER_WRITES,
            what='80 次填充摄取')
        if not settle_first:
            self.assertEqual(filled['capture']['pending'], 2,
                             '填充期间两条长窗单边都不应提前结清')
        reader.sync_to(filled['head'])
        self._bypass_progress(reader, '保留填充')

        # 2b) 读者的旧位置必须过期，且保留线本身仍可继续。
        expired = self._assert_expired(service, stale_at)
        self._bypass_progress(reader, '位置过期')

        # 3) 第二条移动：来源 transit 未监听，reserve 只见到移入半边。
        #    反序工况用短窗，让它自行结清；主工况让它保持待定，并在入槽后
        #    才把等待窗在线缩短，核对既有截止时间不被改写。
        service.write('transit', PAIR_NAME, b'pair-payload')
        service.move('transit', 'reserve', PAIR_NAME)
        if settle_first:
            # 短窗下这条移入必须自行结清，才能与主工况的悬置形成对照。
            if not reader.wait(lambda: len(writes_to(reader.snapshot(), 'reserve', 1,
                                                     PAIR_NAME)) == 1, timeout=5):
                raise RegressionFailure('短窗内第二条移入未结清')
            self.assertEqual(service.desk()['capture']['pending'], 0,
                             '短窗内所有单边都应结清')
        else:
            held = service.wait(lambda desk: desk['capture']['pending'] == 3,
                                what='第二条单边入槽')['capture']['pending']
            self.assertEqual(held, 3)
            shortened = service.publish(expected=2, pair_ms=20)
            self.assertEqual(shortened['revision'], 3)
            self.assertEqual(shortened['policy']['pair_ms'], 20)
            # 长窗 2000ms 远未到期；缩短到 20ms 后若误用新窗，会立刻结清。
            reader.sync_to(service.desk()['head'])
            time.sleep(.2)
            self.assertEqual(service.desk()['capture']['pending'], 3,
                             '在线缩短等待窗不得改变已入槽单边的截止时间')
            self.assertEqual(writes_to(reader.snapshot(), 'reserve', 1, PAIR_NAME), [],
                             '旧窗未到期前不得提前交付该单边')
            self._bypass_progress(reader, '在线缩短等待窗')

        # 4) 旧覆盖写入：先确认成功交付到覆盖 1，作为"已有回执的旧数据"。
        if settle_first:
            service.wait(lambda desk: desk['capture']['pending'] == 0,
                         what='短窗内结清移动单边')
        for index, name in enumerate(OLD_NAMES):
            service.write('reserve', name, f'old-cover-{index}'.encode())
        if not reader.wait(lambda: all(
                1 == len(writes_to(reader.snapshot(), 'reserve', 1, name))
                for name in OLD_NAMES), timeout=5):
            raise RegressionFailure('旧覆盖写入未在失联前完成交付')

        # 5) 工序差异：主工况让三条单边一直悬到断开时才结清。
        # 反序工况全部按短窗自行结清。
        if not settle_first:
            self.assertEqual(service.desk()['capture']['pending'], 3,
                             '断开前三条单边都应仍待定')
        else:
            self.assertEqual(service.desk()['capture']['pending'], 0,
                         '短窗下断开前不应再有待定单边')

        # 6) 同名目录离开：先结清单边，再发出明确断点。
        service.rename_root('reserve', 'detached-reserve')
        service.wait(lambda desk: not _attached(desk, 'reserve'),
                     what='目录失联')
        lost_desk = service.desk()
        self.assertFalse(_attached(lost_desk, 'reserve'))
        # 只有 reserve 的待定单边被结清；press 上那条必须原样留存。
        self.assertEqual(lost_desk['capture']['pending'],
                         0 if settle_first else 1,
                         '失联只结清受影响根的待定半边')

        # 7) 失联后立即读取：断点当场可见，而不是只出现在最后状态。
        lost_head = service.desk()['head']
        reader.sync_to(lost_head)
        mid_lost = [item for item in reader.snapshot() if item.sequence <= lost_head]
        moved = next(item for item in mid_lost
                     if item.change['kind'] == 'moved_out'
                     and item.change['before']['name'] == MOVE_NAME)
        self.assertEqual(moved.change['before'],
                         {'root': 'reserve', 'coverage': 1, 'name': MOVE_NAME})
        self.assertIsNone(moved.change['after'])
        lost = one(mid_lost, 'coverage_lost', root='reserve', coverage=1)
        self.assertEqual(lost.change['reason'], 'directory_detached')
        self.assertLess(moved.sequence, lost.sequence,
                        '受影响的待定单边必须先于覆盖结束结清')
        # 失联只结清受影响根：第二条移入在短窗下早已交付，长窗下此刻才交付。
        paired_end = writes_to(mid_lost, 'reserve', 1, PAIR_NAME)
        self.assertEqual([item.change['kind'] for item in paired_end], ['moved_in'],
                         '受影响根的待定半边必须先于断点结清')
        if not settle_first:
            press_halves = [item for item in mid_lost
                            if item.change['kind'] == 'moved_out'
                            and item.change['before']['name'] == HOLD_NAME]
            self.assertEqual(press_halves, [],
                             'press 上仍在等待窗内的单边不得被 reserve 失联结清')
        self.assertEqual(of_kind(mid_lost, 'coverage_opened'), [],
                         '失联后尚未重接，不得出现重接边界')
        self.assertEqual(of_kind(mid_lost, 'capture_gap'), [],
                         '目录失联不得伪装成内核采集断点')
        self.assertEqual([item.change['after']['name'] for item in of_kind(mid_lost, 'move')],
                         [MOVE_PAIR_NAME],
                         '失联前只应有早已交付的双端移动，未监听目的地不得合成移动')
        self._bypass_progress(reader, '目录失联')

        # 8) 路径缺失时重接必须失败，且不得分配新覆盖号。
        missing = service.get('/v1/reattach', {'root': 'reserve', 'coverage': 1},
                              status=409)
        self.assertEqual(missing.get('errno'), 2, '路径缺失应给出具体 errno')
        still = service.root('reserve')
        self.assertEqual(still['coverage'], 1, '失败的重接不得推进覆盖号')
        self.assertFalse(still['attached'])
        self.assertEqual(of_kind(reader.snapshot(), 'coverage_opened'), [],
                         '失败的重接不得留下成功边界')

        # 9) 按身份结束：原目录回来，或新目录取代。
        if identity == 'original':
            service.restore_root('detached-reserve', 'reserve')
        elif identity == 'replacement':
            service.mkdir('reserve')
        else:
            raise ValueError(identity)
        opened = service.get('/v1/reattach', {'root': 'reserve', 'coverage': 1})
        self.assertEqual(opened['coverage'], 2, '成功重接必须把覆盖号推进一格')
        self.assertTrue(opened['attached'])
        self.assertEqual(opened['inode'] == original['inode'], identity == 'original',
                         '原目录回来应保持 inode，新目录取代必须更换身份')
        self.assertEqual(opened['device'], original['device'], '同一文件系统设备号应稳定')

        # 10) 重接后立即读取：成功边界与目录身份当场成立。
        open_head = service.desk()['head']
        reader.sync_to(open_head)
        mid_open = [item for item in reader.snapshot() if item.sequence <= open_head]
        opened_event = one(mid_open, 'coverage_opened', root='reserve', coverage=2)
        self.assertLess(lost.sequence, opened_event.sequence, '历史断点必须先于重接边界')
        reattached = service.root('reserve')
        self.assertEqual((reattached['coverage'], reattached['attached']), (2, True))
        self.assertEqual(reattached['inode'], opened['inode'])
        self.assertEqual(len(of_kind(mid_open, 'coverage_lost')), 1,
                         '重接后旧断点仍应在连续性账本中可回读')

        # 11) 新覆盖写一条；原进程继续旁路写读。
        service.write('reserve', NEW_NAME, b'new-cover-0')
        if not reader.wait(lambda: len(writes_to(reader.snapshot(), 'reserve', 2, NEW_NAME)) == 1,
                           timeout=5):
            raise RegressionFailure('新覆盖写入未交付')
        self._bypass_progress(reader, '重接后新覆盖')
        current = service.desk()
        self.assertEqual(current['process']['pid'], process['pid'])
        self.assertEqual(current['process']['start_ticks'], process['start_ticks'],
                         '重接不应更换服务进程')
        self.assertEqual(current['instance'], instance)

        # 12) 旧覆盖号重复重接必须拒绝，成功回执不能被重复消费。
        service.get('/v1/reattach', {'root': 'reserve', 'coverage': 1}, status=409)

        # 13) 收尾：停写后最后一条旁路仍须交付，且全程交付中无长停顿。
        #     press 上那条单边也要在等待窗到期后独立结清，且仍属旧覆盖。
        writer.stop()
        if not reader.wait(lambda: any(
                item.change['kind'] == 'moved_out'
                and item.change['before']['name'] == HOLD_NAME
                for item in reader.snapshot()), timeout=5):
            raise RegressionFailure('press 单边未在等待窗到期后结清')
        hold_event = next(item for item in reader.snapshot()
                          if item.change['kind'] == 'moved_out'
                          and item.change['before']['name'] == HOLD_NAME)
        self.assertEqual(hold_event.change['before'],
                         {'root': 'press', 'coverage': 1, 'name': HOLD_NAME})
        self.assertIsNone(hold_event.change['after'])
        # 该单边属于从未失联的 press，覆盖号不得因 reserve 重接而改变。
        final_root = service.root('press')
        self.assertEqual((final_root['coverage'], final_root['attached']), (1, True))
        # 13b) 同名旧数据在新覆盖下重新出现：必须作为新写入另记一条，
        #      不能顶替早已交付的旧回执。
        service.write('reserve', OLD_NAMES[0], b'reappeared-under-new-cover')
        if not reader.wait(lambda: len(writes_to(reader.snapshot(), 'reserve', 2,
                                                 OLD_NAMES[0])) == 1, timeout=5):
            raise RegressionFailure('新覆盖下的同名写入未交付')

        final_head = service.desk()['head']
        reader.sync_to(final_head)
        last = writer.last()
        if last is None or not writes_to(reader.snapshot(), 'press', 1, last):
            raise RegressionFailure(f'停写后最后一条旁路 {last} 未被交付')
        self._assert_bypass_continuity(reader, lost, opened_event)

        # 14) 归属核对使用连续账本与两处过程快照，而非只看最后状态。
        final = reader.snapshot()
        self._assert_ownership(final, mid_lost, mid_open, moved, lost, opened_event,
                               service=service, reader=reader,
                               settle_first=settle_first, stale_at=stale_at,
                               expired=expired)

    # ------------------------------------------------------------------
    # 断言
    # ------------------------------------------------------------------

    def _assert_expired(self, service, stale_at):
        status, expired = service.call(f'/v1/feed?after={stale_at}')
        self.assertEqual(status, 410, f'读者位置 {stale_at} 应已过期：{expired}')
        self.assertNotIn('records', expired, '过期响应不得伪装成空页')
        self.assertGreater(expired['first'], 1)
        self.assertLess(stale_at, expired['first'],
                        '该读者保存的位置必须落在保留线之前')
        return expired

    def _bypass_progress(self, reader, phase):
        before = reader.bypass_count()
        if not reader.wait(lambda: reader.bypass_count() > before, timeout=2):
            raise RegressionFailure(f'{phase} 阶段旁路交付停住')

    def _assert_bypass_continuity(self, reader, lost, opened_event):
        bypass = [item for item in reader.snapshot()
                  if item.change['after'] is not None
                  and item.change['after']['name'].startswith(BYPASS_PREFIX)]
        if len(bypass) < 5:
            raise RegressionFailure(f'旁路交付记录过少：{len(bypass)}')
        self.assertTrue([item for item in bypass if item.sequence < lost.sequence],
                        '失联前没有旁路交付')
        self.assertTrue([item for item in bypass if item.sequence > opened_event.sequence],
                        '重接后没有旁路交付')
        arrivals = [item.arrived for item in sorted(bypass, key=lambda item: item.sequence)]
        largest = max((later - earlier for earlier, later in zip(arrivals, arrivals[1:])),
                      default=0.0)
        self.assertLess(largest, 1.0, f'旁路交付出现 {largest:.2f}s 停顿')

    def _assert_ownership(self, final, mid_lost, mid_open, moved, lost, opened_event,
                          *, service, reader, settle_first, stale_at, expired):
        # 移动交付：真正的双端移动恰好一条；未监听目的地的移动只有移出半边。
        move_edges = writes_to(final, 'reserve', 1, MOVE_NAME)
        self.assertEqual([item.change['kind'] for item in move_edges], ['write', 'moved_out'],
                         '移动的旧覆盖端应恰有一次写入和一次移出结清')
        moves = of_kind(final, 'move')
        self.assertEqual(len(moves), 1, '双端移动应恰好一条记录')
        self.assertEqual(moves[0].change['before'],
                         {'root': 'intake', 'coverage': 1, 'name': MOVE_PAIR_NAME})
        self.assertEqual(moves[0].change['after'],
                         {'root': 'press', 'coverage': 1, 'name': MOVE_PAIR_NAME})
        self.assertFalse([item for item in moves
                          if item.change['before']['name'] == MOVE_NAME],
                         '未监听目的地不得合成双端移动')
        self.assertEqual([item.change['after']['name'] for item in of_kind(final, 'moved_in')],
                         [PAIR_NAME], '唯一的移入单边应来自未监听来源的第二次移动')

        # 历史断点恰好一次；重接边界恰好一次且在其后。
        self.assertEqual(len(of_kind(final, 'coverage_lost')), 1)
        self.assertEqual(len(of_kind(final, 'coverage_opened')), 1)
        self.assertLess(lost.sequence, opened_event.sequence)

        # 第二条移动：来源 transit 未监听，reserve 只见到移入半边。
        # 短窗下它已按移入独立结清；长窗下它一直待到目录失联才被结清，
        # 两种工况的交付序位因此不同。
        second = [item for item in final if any(
            edge['name'] == PAIR_NAME for edge in edges(item.change))]
        self.assertEqual([item.change['kind'] for item in second], ['moved_in'],
                         '未监听来源的移入只能单边结清')
        inbound = second[0]
        self.assertEqual(inbound.change['after'],
                         {'root': 'reserve', 'coverage': 1, 'name': PAIR_NAME})
        self.assertIsNone(inbound.change['before'])
        self.assertLess(inbound.sequence, lost.sequence,
                        '受影响单边必须先于断点结清')
        # 断点前所有可见端点都只能属于旧覆盖。
        for item in final:
            for edge in edges(item.change):
                if item.sequence < lost.sequence:
                    self.assertIn(edge['coverage'], (None, 1),
                                  f'断点前的 {edge} 不得带新覆盖号')
        # 从未失联的 press 上那条单边必须按自己的等待窗结清（短窗下早于失联，
        # 长窗下晚于重接），且始终属于 press 的旧覆盖，不被算到 reserve 上。
        held = [item for item in final
                if item.change['kind'] == 'moved_out'
                and item.change['before']['name'] == HOLD_NAME]
        self.assertEqual(len(held), 1, '另一根的单边应恰好结清一次')
        self.assertEqual(held[0].change['before'],
                         {'root': 'press', 'coverage': 1, 'name': HOLD_NAME})
        if settle_first:
            self.assertLess(held[0].sequence, lost.sequence,
                            '短窗下未失联根的单边应早于失联自行结清')
        else:
            self.assertGreater(held[0].sequence, opened_event.sequence,
                               '未失联根的单边应到自己等待窗到期才结清')

        # 新覆盖写入只带覆盖号 2，且晚于重接边界。
        new_writes = writes_to(final, 'reserve', 2, NEW_NAME)
        self.assertEqual(len(new_writes), 1, '新覆盖写入应恰好交付一次')
        self.assertGreater(new_writes[0].sequence, opened_event.sequence)

        # 旧覆盖数据已发出成功回执，但归属仍是覆盖 1，且早于断点。
        old = []
        for name in OLD_NAMES:
            matches = writes_to(final, 'reserve', 1, name)
            self.assertEqual(len(matches), 1, f'{name} 旧覆盖数据应恰好交付一次')
            self.assertLess(matches[0].sequence, lost.sequence,
                            f'{name} 旧覆盖数据不得跨过断点')
            old.append(matches[0])
            # 已交付成功回执的旧数据不得借重接被算成新覆盖；该名字若在新
            # 覆盖下重新出现，必须在后面单独核对为新写入。
            if name != OLD_NAMES[0]:
                self.assertEqual(writes_to(final, 'reserve', 2, name), [],
                                 f'{name} 旧数据不得被记成新覆盖')

        # 断点前后所有 reserve 端点的覆盖号必须各自唯一。
        for item in final:
            for edge in edges(item.change):
                if edge['root'] != 'reserve':
                    continue
                if item.sequence < lost.sequence:
                    self.assertEqual(edge['coverage'], 1,
                                     f'序位 {item.sequence} 的 {edge} 应属旧覆盖')
                elif item.sequence > opened_event.sequence:
                    self.assertEqual(edge['coverage'], 2,
                                     f'序位 {item.sequence} 的 {edge} 应属新覆盖')

        # 已交付成功回执的旧数据不得借重接被算成新覆盖，哪怕同名文件之后
        # 在新覆盖下重新出现：那必须是一条新的写入，不能顶替旧回执。
        reappeared = writes_to(final, 'reserve', 2, OLD_NAMES[0])[0]
        self.assertGreater(reappeared.sequence, opened_event.sequence,
                           '同名重新出现必须记为新覆盖的新写入')
        original_old = next(item for item in final
                            if item.change['after'] and item.change['after']['name'] == OLD_NAMES[0]
                            and item.change['after']['coverage'] == 1)
        self.assertLess(original_old.sequence, lost.sequence,
                        '旧回执仍须留在旧覆盖一侧，未被新写入顶替')

        # 工序差异：先结清时移动早于旧数据；悬到断开时移动晚于旧数据。
        old_first = min(item.sequence for item in old)
        if settle_first:
            self.assertLess(moved.sequence, old_first,
                            '先结清移动时，移动必须早于旧覆盖数据')
        else:
            self.assertGreater(moved.sequence, max(item.sequence for item in old),
                               '单边悬到断开时，移动必须在旧覆盖数据之后结清')
        self.assertLess(moved.sequence, lost.sequence, '移动结清必须先于失联断点')

        # 两处过程快照支持同一归属，排除"只读最后状态"的碰巧通过。
        self.assertTrue(writes_to(mid_lost, 'reserve', 1, OLD_NAMES[0]))
        self.assertEqual(writes_to(mid_lost, 'reserve', 2, OLD_NAMES[0]), [])
        self.assertEqual(of_kind(mid_lost, 'coverage_opened'), [])
        self.assertEqual(writes_to(mid_open, 'reserve', 2, OLD_NAMES[0]), [])
        self.assertTrue(writes_to(mid_open, 'reserve', 1, OLD_NAMES[0]))
        self.assertEqual(of_kind(mid_open, 'coverage_opened'), [opened_event])

        # 旧位置确实先有效后过期，而不是从未被使用。
        self.assertLess(stale_at, expired['first'])
        self.assertEqual(expired['first'], expired['head'] - RETENTION + 1,
                         '保留线应等于头部减去保留条数')

    # ------------------------------------------------------------------
    # 四个入口
    # ------------------------------------------------------------------

    def test_original_directory_returns_while_half_pending(self):
        self.exercise(settle_first=False, identity='original')

    def test_new_directory_replaces_while_half_pending(self):
        self.exercise(settle_first=False, identity='replacement')

    def test_original_directory_returns_after_settle(self):
        self.exercise(settle_first=True, identity='original')

    def test_new_directory_replaces_after_settle(self):
        self.exercise(settle_first=True, identity='replacement')


class RepeatedRounds(unittest.TestCase):
    """连续复跑 10 轮，整体 45 秒上限；每轮都断言旁路交付没有停。"""

    def test_ten_rounds_with_bypass_still_flowing(self):
        started = time.monotonic()
        for round_index in range(ROUND_REPEATS):
            with self.subTest(round=round_index):
                with Service() as service:
                    self._round(service, round_index)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, ROUND_BUDGET_SECONDS,
                        f'{ROUND_REPEATS} 轮超出 {ROUND_BUDGET_SECONDS:.0f} 秒：{elapsed:.2f}s')

    def _round(self, service, round_index):
        reader = FlowReader(service)
        writer = BypassWriter(service)
        reader.start()
        writer.start()
        try:
            service.publish(expected=1, pair_ms=HOLD_MS, retention=RETENTION)
            original = service.root('reserve')
            service.write('reserve', MOVE_NAME)
            service.move('reserve', 'transit', MOVE_NAME)
            service.wait(lambda desk: desk['capture']['pending'] == 1,
                         what=f'第 {round_index} 轮待定单边')
            stale_at = service.desk()['head']
            self.assertEqual(service.call(f'/v1/feed?after={stale_at}')[0], 200)
            self._progress(reader, round_index, '单边')

            for index in range(FILLER_WRITES):
                service.write('press', f'填充-{index:03d}')
                time.sleep(FILL_PACE)
            filled = service.wait(
                lambda desk: desk['head'] + desk['capture']['pending']
                >= stale_at + FILLER_WRITES,
                what=f'第 {round_index} 轮填充摄取')
            reader.sync_to(filled['head'])
            self.assertEqual(service.desk()['capture']['pending'], 1,
                             '填充期间不应结清单边')
            self._progress(reader, round_index, '填充')

            status, expired = service.call(f'/v1/feed?after={stale_at}')
            self.assertEqual(status, 410, f'第 {round_index} 轮位置未过期')
            self.assertLess(stale_at, expired['first'])
            self.assertNotIn('records', expired)
            self._progress(reader, round_index, '过期')

            service.write('reserve', OLD_NAMES[0])
            if not reader.wait(lambda: len(writes_to(reader.snapshot(), 'reserve', 1,
                                                     OLD_NAMES[0])) == 1, timeout=5):
                raise RegressionFailure(f'第 {round_index} 轮旧覆盖写入未交付')

            service.rename_root('reserve', 'detached-reserve')
            service.wait(lambda desk: not _attached(desk, 'reserve'),
                         what=f'第 {round_index} 轮目录失联')
            lost_head = service.desk()['head']
            reader.sync_to(lost_head)
            mid = [item for item in reader.snapshot() if item.sequence <= lost_head]
            one(mid, 'moved_out')
            one(mid, 'coverage_lost', root='reserve', coverage=1)
            self.assertLess(one(mid, 'moved_out').sequence, one(mid, 'coverage_lost').sequence)
            self._progress(reader, round_index, '失联')

            if round_index % 2 == 0:
                service.restore_root('detached-reserve', 'reserve')
            else:
                service.mkdir('reserve')
            opened = service.get('/v1/reattach', {'root': 'reserve', 'coverage': 1})
            self.assertEqual(opened['coverage'], 2)
            self.assertEqual(opened['inode'] == original['inode'], round_index % 2 == 0)
            open_head = service.desk()['head']
            reader.sync_to(open_head)
            one([item for item in reader.snapshot() if item.sequence <= open_head],
                'coverage_opened', root='reserve', coverage=2)

            service.write('reserve', NEW_NAME)
            if not reader.wait(lambda: len(writes_to(reader.snapshot(), 'reserve', 2,
                                                     NEW_NAME)) == 1, timeout=5):
                raise RegressionFailure(f'第 {round_index} 轮新覆盖写入未交付')
            self.assertEqual(writes_to(reader.snapshot(), 'reserve', 2, OLD_NAMES[0]), [],
                             '旧数据不得被算作新覆盖')
            self._progress(reader, round_index, '重接')

            writer.stop()
            reader.sync_to(service.desk()['head'])
            self.assertTrue(writes_to(reader.snapshot(), 'press', 1, writer.last()),
                            f'第 {round_index} 轮最后一条旁路未交付')
            self.assertIsNone(reader.error, f'第 {round_index} 轮读者异常：{reader.error}')
        finally:
            writer.stop()
            reader.stop()

    def _progress(self, reader, round_index, phase):
        before = reader.bypass_count()
        if not reader.wait(lambda: reader.bypass_count() > before, timeout=2):
            raise RegressionFailure(f'第 {round_index} 轮 {phase} 阶段旁路交付停住')


if __name__ == '__main__':
    unittest.main()
