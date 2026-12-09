"""机会中心。

定位：候选来源 → 准入 → 排序 → 观察 → 提醒的唯一状态所有者。

- 选股只负责「哪些票有可能」（候选来源）
- 策略中心只负责「这票合不合我的规矩」（准入）
- 排序权与观察权归这里，避免两套“今天盯谁”

对外入口：``pipeline.run_close`` / ``watches.summary`` / ``api.router``。
"""

from __future__ import annotations
