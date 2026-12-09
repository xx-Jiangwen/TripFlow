-- 001_create_trip_workspace.sql
-- Trip 工作区持久化表：旅行、行程日、行程项目、旅行资料。
-- 依据：docs/technical/TripFlow_Core_Travel_Workspace_Technical_Design.md §4
--
-- 为什么是独立 migration 而**不是**改写 scripts/init.sql：
--   `/docker-entrypoint-initdb.d` 只在**空数据卷**上执行一次。已经跑过的卷不会
--   重放 init.sql，所以"改 init.sql"对现有环境完全无效——本机 mysql_data 卷里
--   至今只有 users/user_profiles/travel_history 三张表，正是这个机制造成的。
--   迁移文件是可以对既有库重复执行的唯一手段。
--
-- 幂等：全部 IF NOT EXISTS。重复执行安全（迁移记录表另由 runner 维护）。

-- ---------------------------------------------------------------------------
-- trips：一趟旅行。行程与资料的归属根对象。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS trips (
    trip_id      CHAR(36)     NOT NULL COMMENT 'UUID，由应用层生成',
    user_id      VARCHAR(64)  NOT NULL COMMENT '归属用户；当前为本地原型 principal',
    title        VARCHAR(160) NOT NULL,
    -- 目的地数组。首期允许一个或多个城市名；存 JSON 而非逗号串，
    -- 避免"城市名里带逗号"这类无法反解的情况。
    destinations JSON         NOT NULL,
    start_date   DATE         NULL,
    end_date     DATE         NULL,
    notes        TEXT         NULL,
    -- 软删除：删除接口写这一列。首期选软删除而不是级联硬删，
    -- 因为误删一趟旅行会连带丢掉它的全部行程和资料，不可恢复。
    archived_at  DATETIME(3)  NULL,
    version      INT          NOT NULL DEFAULT 1 COMMENT '乐观并发版本，每次更新 +1',
    created_at   DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    updated_at   DATETIME(3)  NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
    PRIMARY KEY (trip_id),
    -- 列表查询固定是"某用户的旅行，按更新时间倒序"，索引照此建。
    KEY idx_trips_user_updated (user_id, archived_at, updated_at),
    CONSTRAINT fk_trips_user FOREIGN KEY (user_id) REFERENCES users (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- itinerary_days：旅行中的一天。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS itinerary_days (
    day_id     CHAR(36)          NOT NULL,
    trip_id    CHAR(36)          NOT NULL,
    day_date   DATE              NULL COMMENT '未定日期时为空，允许先排天序',
    day_index  SMALLINT UNSIGNED NOT NULL COMMENT 'Trip 内从 1 起的顺序',
    notes      TEXT              NULL,
    version    INT               NOT NULL DEFAULT 1,
    created_at DATETIME(3)       NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    updated_at DATETIME(3)       NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
    PRIMARY KEY (day_id),
    -- 天序在 Trip 内唯一。没有它，重排可以产生"两个第 2 天"这种无法解释的状态。
    UNIQUE KEY uq_days_trip_index (trip_id, day_index),
    KEY idx_days_trip_date (trip_id, day_date),
    CONSTRAINT fk_days_trip FOREIGN KEY (trip_id) REFERENCES trips (trip_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- itinerary_items：一天中的一项安排。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS itinerary_items (
    item_id      CHAR(36)          NOT NULL,
    -- trip_id 冗余保存（day_id 已能推出所属 Trip）。代价是多一列，
    -- 收益是"按 Trip 取全部项目"和归属校验不必每次都 JOIN days。
    trip_id      CHAR(36)          NOT NULL,
    day_id       CHAR(36)          NOT NULL,
    item_type    VARCHAR(24)       NOT NULL DEFAULT 'note',
    title        VARCHAR(200)      NOT NULL,
    start_time   TIME              NULL COMMENT '当地时间；首期不存跨时区时间戳',
    end_time     TIME              NULL,
    duration_min SMALLINT UNSIGNED NULL,
    place_name   VARCHAR(200)      NULL,
    address      VARCHAR(500)      NULL,
    lat          DECIMAL(10,7)     NULL,
    lng          DECIMAL(10,7)     NULL,
    notes        TEXT              NULL,
    sort_order   INT UNSIGNED      NOT NULL DEFAULT 0 COMMENT '当日顺序',
    version      INT               NOT NULL DEFAULT 1,
    created_at   DATETIME(3)       NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    updated_at   DATETIME(3)       NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
    PRIMARY KEY (item_id),
    -- 当日顺序唯一。**注意**：这让"交换两项"不能逐条 UPDATE 完成——
    -- MySQL 的唯一约束是逐语句检查的（没有可延迟约束），改第一条时就会撞上
    -- 第二条的旧值。重排必须先把当日整组挪到高位临时的区间再逐个落位，
    -- 见 store.TripStore.renormalize_day_sort（天序是 renormalize_trip_days）。
    UNIQUE KEY uq_items_day_sort (day_id, sort_order),
    KEY idx_items_trip (trip_id),
    CONSTRAINT fk_items_day FOREIGN KEY (day_id) REFERENCES itinerary_days (day_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------------------
-- travel_documents：旅行资料夹中的一条信息。
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS travel_documents (
    document_id       CHAR(36)      NOT NULL,
    trip_id           CHAR(36)      NOT NULL,
    day_id            CHAR(36)      NULL COMMENT '可选关联日期',
    item_id           CHAR(36)      NULL COMMENT '可选关联行程项目',
    category          VARCHAR(32)   NOT NULL DEFAULT 'other',
    title             VARCHAR(200)  NOT NULL,
    event_start       DATETIME      NULL,
    event_end         DATETIME      NULL,
    address           VARCHAR(500)  NULL,
    url               VARCHAR(2048) NULL,
    confirmation_code VARCHAR(128)  NULL,
    notes             TEXT          NULL,
    version           INT           NOT NULL DEFAULT 1,
    created_at        DATETIME(3)   NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
    updated_at        DATETIME(3)   NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
    PRIMARY KEY (document_id),
    KEY idx_docs_trip_category (trip_id, category),
    KEY idx_docs_trip_event (trip_id, event_start),
    KEY idx_docs_day (day_id),
    KEY idx_docs_item (item_id),
    CONSTRAINT fk_docs_trip FOREIGN KEY (trip_id) REFERENCES trips (trip_id) ON DELETE CASCADE,
    -- 删掉某一天时，挂在它上面的资料**不跟着删**，只解除关联退回到整趟旅行级。
    -- 资料常是用户手抄的订单号/地址，因删掉一个行程日而丢失是不可接受的。
    CONSTRAINT fk_docs_day FOREIGN KEY (day_id) REFERENCES itinerary_days (day_id) ON DELETE SET NULL,
    CONSTRAINT fk_docs_item FOREIGN KEY (item_id) REFERENCES itinerary_items (item_id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
