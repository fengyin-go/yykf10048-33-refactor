"""队列管理领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class QueueService(BaseModuleService):
    def run_action(self, entry_id, action):
        entry, message = super().run_action(entry_id, action)
        if entry is not None and action == "队列确认":
            self._write_back_handover(entry)
        return entry, message

    def _write_back_handover(self, entry):
        """队列确认受理后，把真实接收结果回写路由交接清单。

        用交接导出的旧字段（目标队列）核对采用的交接资料，只采用仍可执行
        （未撤回）的队列交接依据。队列事务只回写本模块记录，交接清单的回写
        需要独立的 routing 事务才能持久化。
        """
        from app.store import store
        name = str(entry.get("队列名称") or "").strip()
        if not name:
            return
        with store.edit("routing"):
            for row in store.rows("routing"):
                if row.get("status") == "已撤回":
                    continue
                if str(row.get("目标队列") or "").strip() != name:
                    continue
                row["附注"] = f"队列确认已接收：{name}"

    MODULE = "queue"
    ENTITY = "队列"
    OPERATION_TERM = "队列确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["队列名称", "最大长度", "当前积压", "消费速率", "负责人", "附注"]
    REQUIRED_FIELDS = ["队列名称", "最大长度", "当前积压"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"队列确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
