"""MP4 box 读取与 dvvC（Dolby Vision 配置框）注入。

为什么需要这个模块：ffmpeg 9.1 用 `-c copy` 写 MP4 时不会输出 `dvvC` box（muxer 里根本没有
这个开关），于是切出来的段不再被认成杜比视界。RPU 字节其实还在码流里，缺的只是 sample entry
里那个配置框。这里把源文件 `hvc1/hev1` entry 下的 `dvvC`/`dvcC` 原样搬到产物同一位置，
产物结构就和手机录制时一致（同样是 hvc1 + dvvC），B站 按这个识别杜比视界档。

安全边界：只在 moov 位于文件末尾时注入（ffmpeg 默认就是这样）。若 moov 在 mdat 之前
（faststart），插字节要重写整文件，直接跳过并说明原因，绝不冒险改坏。任何失败都会把文件
按记录的偏移和 tail 完整还原。
"""
from __future__ import annotations

import struct
from pathlib import Path

DOVI_TYPES = (b"dvvC", b"dvcC")
HEVC_ENTRIES = (b"hvc1", b"hev1", b"dvh1", b"dvhe")
MAX_TAIL = 512 << 20          # 需要整体后移的字节数上限，超过就放弃注入


def _boxes(f, start: int, end: int):
    """迭代 [start, end) 内的同级 box，yield (type, box_start, box_size, body_start)。"""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            return
        size, btype = struct.unpack(">I4s", hdr)
        head = 8
        if size == 1:                                  # 64 位 largesize
            big = f.read(8)
            if len(big) < 8:
                return
            size = struct.unpack(">Q", big)[0]
            head = 16
        elif size == 0:                                # 延伸到父区间末尾
            size = end - pos
        if size < head or pos + size > end:
            return
        yield btype, pos, size, pos + head
        pos += size


def _descend(f, start: int, end: int, chain: tuple[bytes, ...]):
    """按固定链路下钻，返回 (最后一个 box 的 body_start, box_end, 各级 (header_offset,size) 列表)。"""
    headers: list[tuple[int, int]] = []
    cur_start, cur_end = start, end
    body = cur_start
    for want in chain:
        found = False
        for btype, bs, bsize, bh in _boxes(f, cur_start, cur_end):
            if btype != want:
                continue
            headers.append((bs, bsize))
            body, cur_start, cur_end = bh, bh, bs + bsize
            found = True
            break
        if not found:
            return None
    return body, cur_end, headers


def _stsd_entries(f, stsd_body: int, stsd_end: int):
    """遍历 stsd 里的 sample entry，yield (entry_type, entry_start, entry_size)。"""
    f.seek(stsd_body)
    head = f.read(8)                                   # version/flags(4) + entry_count(4)
    if len(head) < 8:
        return
    count = struct.unpack(">I", head[4:8])[0]
    pos = stsd_body + 8
    for _ in range(count):
        if pos + 8 > stsd_end:
            return
        f.seek(pos)
        hdr = f.read(8)
        if len(hdr) < 8:
            return
        esize, etype = struct.unpack(">I4s", hdr)
        if esize < 8 or pos + esize > stsd_end:
            return
        yield etype, pos, esize
        pos += esize


def entry_children(f, entry_start: int, entry_size: int):
    """列出 sample entry 的子 box：[(type, 绝对偏移, 总长度)]。

    固定字段长度各家写入器不一致（OPPO 是 86，规范算出来是 88），所以不套公式，
    改成找一个能让子 box 正好铺到 entry 末尾的起点。
    """
    f.seek(entry_start)
    blob = f.read(entry_size)
    if len(blob) < entry_size:
        return []
    for cs in range(60, 120):
        pos, ok = cs, True
        while pos + 8 <= entry_size:
            ln = struct.unpack(">I", blob[pos:pos + 4])[0]
            if ln < 8 or pos + ln > entry_size:
                ok = False
                break
            pos += ln
        if ok and pos == entry_size:
            out, pos = [], cs
            while pos + 8 <= entry_size:
                ln = struct.unpack(">I", blob[pos:pos + 4])[0]
                out.append((blob[pos + 4:pos + 8], entry_start + pos, ln))
                pos += ln
            return out
    return []


def _video_entry(f, size: int):
    """定位视频 sample entry，返回 (定位信息, 顶层 box 列表)。"""
    top = [(bt, bs, bz) for bt, bs, bz, _ in _boxes(f, 0, size)]
    moov = next(((bs, bz, bh) for bt, bs, bz, bh in _boxes(f, 0, size) if bt == b"moov"), None)
    if not moov:
        return None, top
    # 注意：要遍历的是 moov 的 body（bh），从 moov 头部起点开始会把 moov 自己当子 box
    for btype, t_start, t_size, t_body in _boxes(f, moov[2], moov[0] + moov[1]):
        if btype != b"trak":
            continue
        got = _descend(f, t_body, t_start + t_size,
                       (b"mdia", b"minf", b"stbl", b"stsd"))
        if not got:
            continue
        stsd_body, stsd_end, anc = got
        for etype, e_start, e_size in _stsd_entries(f, stsd_body, stsd_end):
            if etype in HEVC_ENTRIES:
                # 祖先 size 字段：moov 和 trak 都不在 _descend 的链路里（它们是外层循环拿到的），
                # 少加任何一级，注入后 box 树就对不上，ffprobe 会直接报 STSC/STCO 矛盾
                heads = [a[0] for a in anc] + [moov[0], t_start, e_start]
                return ({"etype": etype, "start": e_start, "size": e_size,
                         "headers": heads,
                         "moov": (moov[0], moov[1]), "top": top}), top
    return None, top


def read_dovi_box(src: str | Path) -> bytes | None:
    """从源文件取出杜比配置框（含 8 字节 box 头）。"""
    p = Path(src)
    size = p.stat().st_size
    with open(p, "rb") as f:
        loc, _ = _video_entry(f, size)
        if not loc:
            return None
        for btype, off, ln in entry_children(f, loc["start"], loc["size"]):
            if btype in DOVI_TYPES:
                f.seek(off)
                return f.read(ln)
    return None


def sample_entry_type(src: str | Path) -> str | None:
    p = Path(src)
    with open(p, "rb") as f:
        loc, _ = _video_entry(f, p.stat().st_size)
        return loc["etype"].decode("latin-1") if loc else None


def inject(src: str | Path, dst: str | Path) -> dict:
    """把 src 的 dvvC 注入 dst。返回 {ok, changed, reason}，任何失败都不留半成品。"""
    box = read_dovi_box(src)
    if not box:
        return {"ok": True, "changed": False, "reason": "源文件没有 dvvC，无需注入"}
    p = Path(dst)
    if not p.exists():
        return {"ok": False, "changed": False, "reason": "产物不存在"}
    size = p.stat().st_size
    with open(p, "r+b") as f:
        loc, _ = _video_entry(f, size)
        if not loc:
            return {"ok": False, "changed": False, "reason": "产物里找不到 HEVC sample entry"}
        body_end = loc["start"] + loc["size"]
        for btype, _off, _ln in entry_children(f, loc["start"], loc["size"]):
            if btype in DOVI_TYPES:
                return {"ok": True, "changed": False, "reason": "产物已带 dvvC"}
        # 插入点 = entry 末尾，追加成最后一个子 box
        ip = body_end
        top = loc["top"]
        mdat_ends = [bs + bz for bt, bs, bz in top if bt == b"mdat"]
        moov_end = loc["moov"][0] + loc["moov"][1]
        if ip < max(mdat_ends or [0]):
            return {"ok": False, "changed": False,
                    "reason": "moov 在 mdat 之前（faststart），注入需重写整文件，已跳过"}
        if size - ip > MAX_TAIL:
            return {"ok": False, "changed": False,
                    "reason": f"需后移 {size - ip} 字节超过上限，已跳过"}
        f.seek(ip)
        tail = f.read()
        n = len(box)
        orig: dict[int, int] = {}
        for off in loc["headers"]:
            f.seek(off)
            orig[off] = struct.unpack(">I", f.read(4))[0]

        def restore():
            for off, cur in orig.items():
                f.seek(off)
                f.write(struct.pack(">I", cur))
            f.seek(ip)
            f.write(tail)
            f.truncate(size)

        try:
            for off, cur in orig.items():               # 祖先 size 全在 ip 之前，可原地改
                f.seek(off)
                f.write(struct.pack(">I", cur + n))
            f.seek(ip)
            f.write(box)
            f.write(tail)
            f.truncate(ip + n + len(tail))
            f.flush()
        except OSError as e:
            restore()
            return {"ok": False, "changed": False, "reason": f"注入失败已还原: {e}"}

    # 写完必须自证：重新解析一遍，读不回同一块 box 就整份还原，绝不留"看起来成功"的半成品
    if read_dovi_box(dst) != box:
        with open(p, "r+b") as f:
            restore()
        return {"ok": False, "changed": False, "reason": "注入后自检未通过，已完整还原"}
    return {"ok": True, "changed": True,
            "reason": f"已注入 dvvC（{loc['etype'].decode('latin-1')} entry，{n} 字节）"}


def has_dovi(path: str | Path) -> bool:
    return read_dovi_box(path) is not None
