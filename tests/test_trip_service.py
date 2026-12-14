"""Trip 工作区 Service + Store 集成测试（需要 MySQL）。

跑法：``./scripts/dev_up.sh`` 起三件套（或 ``docker compose up -d``）后
``pytest tests/test_trip_service.py``。

**用独立测试库**（``tripflow_test``），不碰开发库——见 conftest_trips 的说明。

覆盖的是技术稿 §11 里"Service 层"与"Store 层"要求的那几项，外加几个
**顺序语义**的用例：`sort_order` / `day_index` 的唯一约束让"重排"成为
本模块最容易写错的地方，而它出错的方式（偶发的唯一键冲突）恰好是最难
归因的一类，所以每个重排路径都单独立了一条用例。
"""

from __future__ import annotations

import pytest

from src.trips import schemas
from src.trips.errors import Conflict, NotFound, ValidationFailed

pytestmark = pytest.mark.asyncio

# 夹具定义在 tests/conftest.py，pytest 自动注入；此处无需 import。
# 显式 import 反而会让上面的 ``pytestmark`` 与夹具名冲突（pytest 1.x 会报
# "'svc' not found in `yield` fixtures"）。


# ---------------------------------------------------------------------------
# Trip CRUD
# ---------------------------------------------------------------------------


async def test_create_and_get_trip(svc, user_id):  # noqa: F811
    """创建后能读回，且字段与写入一致（验收：创建并重新打开）。"""
    created = await svc.create_trip(user_id, schemas.TripCreate(
        title="  成都周末  ", destinations=["成都", "成都", " 重庆 "],
        start_date="2026-12-12", end_date="2026-12-14", notes="周五晚到",
    ))
    assert created["title"] == "成都周末", "title 未去首尾空白"
    assert created["destinations"] == ["成都", "重庆"], (
        f"目的地未去重/去空白: {created['destinations']}"
    )
    assert created["origin"] == "saved"
    assert created["version"] == 1

    got = await svc.get_trip(created["trip_id"], user_id)
    assert got["title"] == "成都周末"
    assert got["start_date"].isoformat() == "2026-12-12"


async def test_trip_list_is_newest_first(svc, user_id):  # noqa: F811
    a = await svc.create_trip(user_id, schemas.TripCreate(title="先建的"))
    b = await svc.create_trip(user_id, schemas.TripCreate(title="后建的"))
    # 更新 a，让它的 updated_at 变成最新——列表按"最近改动的在前"
    await svc.update_trip(a["trip_id"], user_id,
                          schemas.TripPatch(title="改过的"), a["version"])
    rows = await svc.list_trips(user_id)
    assert [r["title"] for r in rows] == ["改过的", "后建的"], (
        f"排序应为 updated_at DESC: {[r['title'] for r in rows]}"
    )


async def test_end_before_start_is_rejected(svc, user_id):  # noqa: F811
    """日期范围校验必须发生在**合并后的结果**上。

    只传 end_date 的 PATCH 也要和库里已有的 start_date 比——
    只看请求体里的字段会漏掉这种情况（请求里没有 start_date）。
    """
    t = await svc.create_trip(user_id, schemas.TripCreate(
        title="x", start_date="2026-12-12"))
    with pytest.raises(ValidationFailed):
        await svc.update_trip(t["trip_id"], user_id,
                              schemas.TripPatch(end_date="2026-12-01"), t["version"])


async def test_version_conflict_returns_conflict(svc, user_id):  # noqa: F811
    """乐观并发：拿旧版本号更新必须失败，而不是静默覆盖。"""
    t = await svc.create_trip(user_id, schemas.TripCreate(title="v1"))
    await svc.update_trip(t["trip_id"], user_id,
                          schemas.TripPatch(title="v2"), t["version"])
    with pytest.raises(Conflict):
        # 再用 version=1 提交一次（那是过期的基点）
        await svc.update_trip(t["trip_id"], user_id,
                              schemas.TripPatch(title="v3"), 1)


async def test_patch_with_no_fields_still_checks_version(svc, user_id):  # noqa: F811
    """空 PATCH 也必须校验版本。

    不校验的话，客户端拿一个过期版本提交"什么都没改"，会收到 200 并以为
    自己的基点是新的——下一次真正的修改才突然冲突，那时已经很难归因。
    """
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    await svc.update_trip(t["trip_id"], user_id, schemas.TripPatch(title="y"), 1)
    with pytest.raises(Conflict):
        await svc.update_trip(t["trip_id"], user_id, schemas.TripPatch(), 1)


async def test_explicit_null_clears_a_field(svc, user_id):  # noqa: F811
    """显式传 null 是"清空"，不是"不改"。

    这两者靠 ``model_fields_set`` 区分。用 ``exclude_none`` 实现会把它俩
    混成一件事，于是备注一旦写上就再也删不掉了。
    """
    t = await svc.create_trip(user_id, schemas.TripCreate(
        title="x", notes="有备注"))
    out = await svc.update_trip(t["trip_id"], user_id,
                                schemas.TripPatch(notes=None), t["version"])
    assert out["notes"] is None, "显式 null 未能清空备注"


async def test_archive_hides_trip_from_reads(svc, user_id):  # noqa: F811
    """软删除后，读取接口一律看不到它（验收：删除后不再出现）。"""
    t = await svc.create_trip(user_id, schemas.TripCreate(title="要删的"))
    await svc.delete_trip(t["trip_id"], user_id, t["version"])
    with pytest.raises(NotFound):
        await svc.get_trip(t["trip_id"], user_id)
    assert await svc.list_trips(user_id) == []


async def test_other_users_trip_is_not_found(svc, user_id):  # noqa: F811
    """别人的旅行按"不存在"处理（404），不是 403。

    区分开会变成一个探测接口：攻击者可以据此枚举出哪些 trip_id 真实存在。
    """
    t = await svc.create_trip(user_id, schemas.TripCreate(title="我的"))
    with pytest.raises(NotFound):
        await svc.get_trip(t["trip_id"], "someone_else")


# ---------------------------------------------------------------------------
# Day
# ---------------------------------------------------------------------------


async def test_days_append_in_order(svc, user_id):  # noqa: F811
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    for i in range(3):
        await svc.create_day(t["trip_id"], user_id,
                             schemas.DayCreate(day_date=f"2026-12-1{i+1}"))
    detail = await svc.get_trip_detail(t["trip_id"], user_id)
    assert [d["day_index"] for d in detail["days"]] == [1, 2, 3]


async def test_inserting_day_shifts_later_days(svc, user_id):  # noqa: F811
    """插入到中间位置时，其后各天依次后移且**不撞唯一约束**。

    这是 `UNIQUE(trip_id, day_index)` 下最容易写错的一处：逐条 UPDATE
    必然在"改第一条"时撞上第二条的旧值。
    """
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    d1 = await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())
    d2 = await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())
    await svc.create_day(t["trip_id"], user_id, schemas.DayCreate(day_index=1))

    detail = await svc.get_trip_detail(t["trip_id"], user_id)
    idx = {d["day_id"]: d["day_index"] for d in detail["days"]}
    assert len(detail["days"]) == 3
    assert idx[d1["day_id"]] == 2, "原第 1 天未后移"
    assert idx[d2["day_id"]] == 3, "原第 2 天未后移"
    assert sorted(idx.values()) == [1, 2, 3], "天序出现空洞或重复"


async def test_delete_day_closes_the_gap(svc, user_id):  # noqa: F811
    """删掉中间一天后，后续天序必须补位——否则下次追加会算出偏大的序号。"""
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    d1 = await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())
    d2 = await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())
    d3 = await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())

    await svc.delete_day(t["trip_id"], user_id, d2["day_id"], None)
    detail = await svc.get_trip_detail(t["trip_id"], user_id)
    idx = {d["day_id"]: d["day_index"] for d in detail["days"]}
    assert idx == {d1["day_id"]: 1, d3["day_id"]: 2}, f"未补位: {idx}"


async def test_day_index_out_of_range_is_rejected(svc, user_id):  # noqa: F811
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())
    with pytest.raises(Conflict):
        await svc.create_day(t["trip_id"], user_id, schemas.DayCreate(day_index=99))


async def test_deleting_day_keeps_its_documents(svc, user_id):  # noqa: F811
    """删掉一天，挂在它上面的资料**不跟着删**，只解除关联。

    资料常是用户手抄的订单号和地址。因删掉一个行程日而丢失是不可接受的，
    所以外键用 ON DELETE SET NULL 而不是 CASCADE。
    """
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    d = await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())
    doc = await svc.create_document(t["trip_id"], user_id, schemas.DocumentCreate(
        title="酒店确认单", category="hotel", day_id=d["day_id"]))

    await svc.delete_day(t["trip_id"], user_id, d["day_id"], None)

    kept = await svc.get_document(t["trip_id"], user_id, doc["document_id"])
    assert kept["day_id"] is None, "资料应退回整趟旅行级，而不是被删除"


# ---------------------------------------------------------------------------
# Item 与排序
# ---------------------------------------------------------------------------


async def _trip_with_day(svc, user_id, n_items=0):
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    d = await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())
    items = []
    for i in range(n_items):
        items.append(await svc.create_item(
            t["trip_id"], user_id, d["day_id"],
            schemas.ItemCreate(title=f"项目{i}", item_type="poi")))
    return t, d, items


async def test_items_append_with_contiguous_sort_order(svc, user_id):  # noqa: F811
    t, d, items = await _trip_with_day(svc, user_id, 3)
    got = await svc.get_trip_detail(t["trip_id"], user_id)
    assert [i["sort_order"] for i in got["items"]] == [0, 1, 2]


async def test_insert_item_at_position_shifts_others(svc, user_id):  # noqa: F811
    t, d, items = await _trip_with_day(svc, user_id, 3)
    await svc.create_item(t["trip_id"], user_id, d["day_id"],
                          schemas.ItemCreate(title="插队的", sort_order=1))
    got = await svc.get_trip_detail(t["trip_id"], user_id)
    order = [i["title"] for i in sorted(got["items"], key=lambda x: x["sort_order"])]
    assert order == ["项目0", "插队的", "项目1", "项目2"], order
    assert [i["sort_order"] for i in sorted(got["items"], key=lambda x: x["sort_order"])] \
        == [0, 1, 2, 3]


async def test_resort_item_within_day(svc, user_id):  # noqa: F811
    """把最后一项挪到最前，其余依次后移。"""
    t, d, items = await _trip_with_day(svc, user_id, 3)
    await svc.update_item(t["trip_id"], user_id, items[2]["item_id"],
                          schemas.ItemPatch(sort_order=0))
    got = await svc.get_trip_detail(t["trip_id"], user_id)
    order = [i["title"] for i in sorted(got["items"], key=lambda x: x["sort_order"])]
    assert order == ["项目2", "项目0", "项目1"], order
    assert [i["sort_order"] for i in sorted(got["items"], key=lambda x: x["sort_order"])] \
        == [0, 1, 2], "重排后序号必须连续无重复"


async def test_sort_order_out_of_range_is_clamped_not_crashed(svc, user_id):  # noqa: F811
    """位置超出当日项目数时夹到末尾，而不是抛唯一键冲突。

    客户端"拖到最后"时算出的位置可能比实际项数大（比如它拿的是过期列表），
    这属于正常竞争，不该报 500。
    """
    t, d, items = await _trip_with_day(svc, user_id, 2)
    out = await svc.update_item(t["trip_id"], user_id, items[0]["item_id"],
                                schemas.ItemPatch(sort_order=99))
    got = await svc.get_trip_detail(t["trip_id"], user_id)
    assert sorted(i["sort_order"] for i in got["items"]) == [0, 1]
    assert out["sort_order"] == 1, "应夹到当日最后一个位置"


async def test_delete_item_closes_gap(svc, user_id):  # noqa: F811
    t, d, items = await _trip_with_day(svc, user_id, 3)
    await svc.delete_item(t["trip_id"], user_id, items[1]["item_id"], None)
    got = await svc.get_trip_detail(t["trip_id"], user_id)
    assert sorted(i["sort_order"] for i in got["items"]) == [0, 1], (
        "删除后序号出现空洞，后续追加会算出偏大的位置"
    )


async def test_move_item_across_days(svc, user_id):  # noqa: F811
    """跨日移动：源日补位、目标日腾位，两边序号都保持连续。"""
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    d1 = await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())
    d2 = await svc.create_day(t["trip_id"], user_id, schemas.DayCreate())
    a = await svc.create_item(t["trip_id"], user_id, d1["day_id"],
                              schemas.ItemCreate(title="A"))
    b = await svc.create_item(t["trip_id"], user_id, d1["day_id"],
                              schemas.ItemCreate(title="B"))
    c = await svc.create_item(t["trip_id"], user_id, d2["day_id"],
                              schemas.ItemCreate(title="C"))

    moved = await svc.move_item(t["trip_id"], user_id, a["item_id"],
                                schemas.ItemMove(target_day_id=d2["day_id"],
                                                 position=0))
    assert moved["day_id"] == d2["day_id"]
    assert moved["sort_order"] == 0

    got = await svc.get_trip_detail(t["trip_id"], user_id)
    by_day: dict[str, list] = {}
    for i in got["items"]:
        by_day.setdefault(i["day_id"], []).append(i)
    for day_id, rows in by_day.items():
        rows.sort(key=lambda x: x["sort_order"])
        assert [r["sort_order"] for r in rows] == list(range(len(rows))), (
            f"日 {day_id} 序号不连续: {[r['sort_order'] for r in rows]}"
        )
    assert [r["title"] for r in by_day[d1["day_id"]]] == ["B"], "源日未补位"
    assert [r["title"] for r in by_day[d2["day_id"]]] == ["A", "C"], "目标日顺序错"


async def test_move_to_unknown_day_is_not_found(svc, user_id):  # noqa: F811
    t, d, items = await _trip_with_day(svc, user_id, 1)
    with pytest.raises(NotFound):
        await svc.move_item(t["trip_id"], user_id, items[0]["item_id"],
                            schemas.ItemMove(target_day_id="nonexistent"))


async def test_item_cannot_be_created_in_another_trips_day(svc, user_id):  # noqa: F811
    """跨 Trip 关联必须被挡下（技术稿 §12 列为风险）。"""
    t1 = await svc.create_trip(user_id, schemas.TripCreate(title="t1"))
    t2 = await svc.create_trip(user_id, schemas.TripCreate(title="t2"))
    d2 = await svc.create_day(t2["trip_id"], user_id, schemas.DayCreate())
    with pytest.raises(NotFound):
        await svc.create_item(t1["trip_id"], user_id, d2["day_id"],
                              schemas.ItemCreate(title="我挂错 Trip 了"))


# ---------------------------------------------------------------------------
# 资料夹
# ---------------------------------------------------------------------------


async def test_document_confirmation_code_is_masked_in_list(svc, user_id):  # noqa: F811
    """列表接口不回显确认号，单条详情才给。

    确认号是敏感字段（技术稿 §12）。列表是"随手扫一眼"的场景，
    没有理由把订单号铺在一屏里。
    """
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    doc = await svc.create_document(t["trip_id"], user_id, schemas.DocumentCreate(
        title="机票", category="flight", confirmation_code="ABC123"))

    listed = await svc.list_documents(t["trip_id"], user_id)
    assert listed[0]["confirmation_code"] is None, "列表泄漏了确认号"

    one = await svc.get_document(t["trip_id"], user_id, doc["document_id"])

    assert one["confirmation_code"] == "ABC123", "详情该给真实值"


async def test_documents_filter_by_category(svc, user_id):  # noqa: F811
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    await svc.create_document(t["trip_id"], user_id,
                              schemas.DocumentCreate(title="酒店", category="hotel"))
    await svc.create_document(t["trip_id"], user_id,
                              schemas.DocumentCreate(title="门票", category="ticket"))
    rows = await svc.list_documents(t["trip_id"], user_id, category="hotel")
    assert [r["title"] for r in rows] == ["酒店"]


async def test_document_linked_to_other_trips_item_is_rejected(svc, user_id):  # noqa: F811
    """资料不能关联到别的 Trip 的行程项（技术稿 §4.1）。"""
    t1 = await svc.create_trip(user_id, schemas.TripCreate(title="t1"))
    t2 = await svc.create_trip(user_id, schemas.TripCreate(title="t2"))
    d2 = await svc.create_day(t2["trip_id"], user_id, schemas.DayCreate())
    i2 = await svc.create_item(t2["trip_id"], user_id, d2["day_id"],
                               schemas.ItemCreate(title="别人的项目"))
    with pytest.raises(NotFound):
        await svc.create_document(t1["trip_id"], user_id,
                                  schemas.DocumentCreate(title="x", item_id=i2["item_id"]))


async def test_document_version_conflict(svc, user_id):  # noqa: F811
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    doc = await svc.create_document(t["trip_id"], user_id,
                                    schemas.DocumentCreate(title="v1"))
    await svc.update_document(t["trip_id"], user_id, doc["document_id"],
                              schemas.DocumentPatch(title="v2"), doc["version"])
    with pytest.raises(Conflict):
        await svc.update_document(t["trip_id"], user_id, doc["document_id"],
                                  schemas.DocumentPatch(title="v3"), doc["version"])


async def test_trip_detail_carries_document_count_not_full_list(svc, user_id):  # noqa: F811
    """详情只给资料计数，不给列表（技术稿 §5.1「避免无界返回完整资料」）。"""
    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    for i in range(3):
        await svc.create_document(t["trip_id"], user_id,
                                  schemas.DocumentCreate(title=f"资料{i}"))
    detail = await svc.get_trip_detail(t["trip_id"], user_id)
    assert detail["document_count"] == 3
    assert "documents" not in detail, "详情不应内嵌完整资料列表"


# ---------------------------------------------------------------------------
# 数据跨进程存活（验收：数据经过服务重启仍然存在）
# ---------------------------------------------------------------------------


async def test_data_survives_pool_recreation(trip_pool, user_id, trip_dsn):  # noqa: F811
    """关掉池再建一个新的，数据仍在——证明它落在 MySQL 而不是进程内存。

    这正是"抛开 AI 也能用"的前提：会话对象会随进程消失，Trip 数据不会。

    **新池必须用 ``trip_dsn``（测试库）而不是 ``create_pool()`` 的默认值**：
    默认值指向开发库，那样这条用例读不到刚写的数据，失败信息会指向"数据没
    持久化"这个错误方向，而事实只是连错了库。
    """
    from src.trips.service import TripService
    from src.trips.store import TripStore
    from src.trips import db as trip_db

    s1 = TripService(TripStore(trip_pool))
    t = await s1.create_trip(user_id, schemas.TripCreate(title="跨进程存活"))

    pool2 = await trip_db.create_pool(trip_dsn)
    try:
        s2 = TripService(TripStore(pool2))
        got = await s2.get_trip(t["trip_id"], user_id)
        assert got["title"] == "跨进程存活"
    finally:
        await trip_db.close_pool(pool2)


# ---------------------------------------------------------------------------
# 序号上界（纯算术的"上界与列宽对齐"用例在 test_trip_migrate.py，
# 因为本模块整体带 asyncio 标记，同步用例放这里会被 pytest 告警）
# ---------------------------------------------------------------------------


async def test_day_index_above_schema_bound_is_rejected(svc, user_id):  # noqa: F811
    """超出上界的 day_index 在 schema 层就被挡下，而不是打进 SQL 报越界。

    Pydantic 的 ValidationError 与领域错误不同，但重要的是它在**触碰数据库
    之前**就拒绝了——不会留下半完成状态，也不会把列宽错误暴露成 500。
    """
    from pydantic import ValidationError

    t = await svc.create_trip(user_id, schemas.TripCreate(title="x"))
    with pytest.raises(ValidationError):
        await svc.create_day(t["trip_id"], user_id,
                             schemas.DayCreate(day_index=schemas.MAX_DAY_INDEX + 1))


async def test_sort_order_above_schema_bound_is_rejected(svc, user_id):  # noqa: F811
    """超出上界的 sort_order 同理被 schema 挡下。"""
    from pydantic import ValidationError

    t, d, _ = await _trip_with_day(svc, user_id, 1)
    with pytest.raises(ValidationError):
        await svc.create_item(t["trip_id"], user_id, d["day_id"],
                              schemas.ItemCreate(title="x",
                                                 sort_order=schemas.MAX_SORT_ORDER + 1))
