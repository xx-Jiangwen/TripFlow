-- 000_ensure_users.sql
-- 确保 users 表存在——工作区外键的依赖。
--
-- **为什么需要这个文件**：`trips.user_id` 有指向 `users(user_id)` 的外键，
-- 而 `users` 原本只由 `scripts/init.sql` 创建。init.sql 由 MySQL 容器的
-- `/docker-entrypoint-initdb.d` 执行，**只在空数据卷上跑一次**；更要紧的是，
-- 它只对 `MYSQL_DATABASE` 指定的那个库运行。
--
-- 后果是迁移链**不自足**：任何"不是那个库"或"不是那个卷"的环境里跑迁移，
-- 都会在 001 的建表上失败，报
-- "Failed to open the referenced table 'users'"。
-- 实测就是这样暴露的——测试用独立库 `tripflow_test`，001 立刻失败；
-- 而在开发库上它看起来完全正常，因为 init.sql 早就建过 users 了。
-- **"在开发库上能跑"不是迁移正确的证据。**
--
-- 用 IF NOT EXISTS：与 init.sql 重复执行也安全（谁先跑都行）。
-- 定义与 init.sql 中的 users 保持一致，避免两处 schema 漂移。

CREATE TABLE IF NOT EXISTS users (
    user_id    VARCHAR(64) PRIMARY KEY,
    nickname   VARCHAR(64),
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
