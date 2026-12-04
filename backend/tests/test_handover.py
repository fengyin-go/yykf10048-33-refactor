#交接与租约幂等测试-租约调度网关
import asyncio
import uuid

from starlette.datastructures import QueryParams

from app.routers.resource import assemble_filters, export_entries, list_entries
from app.services import service_for


class StubRequest:
    """最小请求替身：资源接口只读取 query_params。"""

    def __init__(self, query: str = ""):
        self.query_params = QueryParams(query)


def uid() -> str:
    return uuid.uuid4().hex[:8]


def export_body(response) -> str:
    async def collect():
        return "".join([chunk async for chunk in response.body_iterator])
    return asyncio.run(collect())


class TestFilterAssembly:
    def test_list_and_export_share_filters(self):
        svc = service_for("routing")
        req = StubRequest("规则名称= 样例 &status=待确认&page=3&未知字段=x")
        filters = assemble_filters(svc, req.query_params)
        # 仅保留清单字段、去空白、忽略空值；分页与未知字段不进筛选
        assert filters == {"规则名称": "样例"}

    def test_pending_routes_page_info_unchanged(self):
        req = StubRequest("")
        result = list_entries(
            "routing", req, keyword=None, status="待确认", page=1, size=20)
        assert result.page == 1 and result.size == 20
        assert result.total == len(result.items) or result.total >= len(result.items)
        assert all(row["status"] == "待确认" for row in result.items)

    def test_export_matches_list_read(self):
        svc = service_for("routing")
        req = StubRequest("")
        page = list_entries(
            "routing", req, keyword=None, status="待确认", page=1, size=1_000_000)
        response = export_entries("routing", req, keyword=None, status="待确认")
        body = export_body(response)
        lines = body.splitlines()
        # UTF-8 表头（BOM）与列序不变
        assert lines[0] == "﻿id,规则名称,匹配条件,目标队列,优先级,负责人,附注,status"
        # 交接清单的读取结果与列表口径一致
        assert len(lines) - 1 == len(page.items)
        assert all(line.endswith(",待确认") for line in lines[1:])

    def test_export_keeps_formula_escaping(self):
        svc = service_for("routing")
        marker = f"=EX{uid()}"
        entry, missing = svc.create_entry({
            "规则名称": marker, "匹配条件": "m", "目标队列": "q"})
        assert not missing and entry is not None
        req = StubRequest("")
        response = export_entries("routing", req, keyword=None, status="草稿")
        body = export_body(response)
        assert f"'{marker}" in body


class TestLeaseIdempotency:
    def _create(self, number: str, queue: str = "Q32"):
        svc = service_for("lease")
        return svc.create_entry({
            "租约编号": number, "任务类型": queue,
            "分配时间": "2026-12-04", "过期时间": "2026-12-05",
            "负责人": "值班员", "附注": ""})

    def _executable(self, number: str):
        svc = service_for("lease")
        rows, _ = svc.list_entries(filters={"租约编号": number}, page=1, size=1_000_000)
        return [r for r in rows
                if str(r.get("租约编号", "")).strip() == number
                and r.get("status") != "已撤回"]

    def test_resubmit_does_not_issue_second_lease(self):
        number = f"A1-{uid()}"
        first, missing = self._create(number)
        assert not missing and first is not None
        # 接收反馈迟到后重传原资料与请求号
        second, missing = self._create(number)
        assert not missing and second is not None
        # 受理结果是同一份在案租约，没有第二份可执行租约
        assert second["id"] == first["id"]
        assert len(self._executable(number)) == 1

    def test_revoked_request_number_can_be_reused(self):
        svc = service_for("lease")
        number = f"A2-{uid()}"
        first, _ = self._create(number, queue="Q32")
        # 旧资格解除：撤回在案租约
        done, _ = svc.run_action(first["id"], "撤回记录")
        assert done is not None and done["status"] == "已撤回"
        # 值班员用同一份请求号改由可用队列接收
        second, missing = self._create(number, queue="Q99")
        assert not missing and second is not None
        assert second["id"] != first["id"]
        assert second["任务类型"] == "Q99"
        # 两次受理依据都可核对：一撤一在执行
        rows, _ = svc.list_entries(filters={"租约编号": number}, page=1, size=1_000_000)
        pair = [r for r in rows if str(r.get("租约编号", "")).strip() == number]
        assert len(pair) == 2
        assert len(self._executable(number)) == 1


class TestQueueConfirmWriteBack:
    def test_confirm_writes_back_to_executable_routes_only(self):
        routing = service_for("routing")
        queue = service_for("queue")
        name = f"Q{uid()}"
        note = f"原始附注{uid()}"
        active, missing = routing.create_entry({
            "规则名称": "r1", "匹配条件": "m", "目标队列": name, "附注": note})
        assert not missing and active is not None
        revoked, _ = routing.create_entry({
            "规则名称": "r2", "匹配条件": "m", "目标队列": name, "附注": note})
        routing.run_action(revoked["id"], "撤回记录")
        other, _ = routing.create_entry({
            "规则名称": "r3", "匹配条件": "m", "目标队列": f"X{uid()}", "附注": note})

        qentry, missing = queue.create_entry({
            "队列名称": name, "最大长度": "10", "当前积压": "0"})
        assert not missing and qentry is not None
        done, message = queue.run_action(qentry["id"], "队列确认")
        assert done is not None and done["status"] == "已确认"

        # 真实结果回写仍可执行的交接依据
        assert routing.get_entry(active["id"])["附注"] == f"队列确认已接收：{name}"
        # 已撤回的交接依据不采用，其他队列的清单不受影响
        assert routing.get_entry(revoked["id"])["附注"] == note
        assert routing.get_entry(other["id"])["附注"] == note
