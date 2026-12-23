"""videocut-studio 核心引擎

设计要点（与 README 对应）：
1. 无损切割 = stream copy，不重编码。码率/编解码/位深/Dolby Vision 元数据全部原样搬运。
2. copy 只能切在关键帧上，因此所有切点先经 keyframe 索引吸附，UI 如实显示吸附偏差。
3. 精确到帧是可选路径（局部重编码），接口在 plan.PlanOptions.mode 预留。
4. 每次切割后强制 verify：比对源与每段的流指纹，尤其 Dolby Vision 是否存活。
"""

__all__ = ["ffproc", "probe", "index", "plan", "cut", "verify"]
__version__ = "0.1.0"
