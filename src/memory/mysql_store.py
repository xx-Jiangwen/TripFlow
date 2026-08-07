"""MySQL 强事实存储 — 用户画像 + 乐观锁"""
import json
import re
from src.memory.models import UserProfile


class MySQLStore:
    def __init__(self, pool=None, dsn: str | None = None):
        if pool is not None:
            self.pool = pool
        else:
            self._dsn = dsn or "mysql+aiomysql://root:tripflow@localhost:3306/tripflow"
            self.pool = None

    async def _ensure_pool(self):
        if self.pool is None:
            self.pool = await self._create_pool()
        return self.pool

    async def _create_pool(self):
        import aiomysql
        m = re.match(r"mysql\+aiomysql://(\w+):(\w+)@([\w.]+):(\d+)/(\w+)", self._dsn)
        if not m:
            raise ValueError(f"Invalid MySQL DSN: {self._dsn}")
        user, pw, host, port, db = m.groups()
        return await aiomysql.create_pool(
            host=host, port=int(port), user=user, password=pw, db=db,
            autocommit=False, charset="utf8mb4",
        )

    async def get_or_create_user(self, user_id: str) -> str:
        pool = await self._ensure_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "INSERT IGNORE INTO users (user_id) VALUES (%s)", (user_id,))
            await conn.commit()
        return user_id

    async def get_profile(self, user_id: str) -> UserProfile | None:
        pool = await self._ensure_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT user_id, dietary_restrictions, travel_style, "
                    "budget_pref_cny, interests, travel_companions, version "
                    "FROM user_profiles WHERE user_id=%s", (user_id,))
                row = await cur.fetchone()
        if not row:
            return None
        return UserProfile(
            user_id=row[0],
            dietary_restrictions=json.loads(row[1]),
            travel_style=row[2],
            budget_pref_cny=row[3],
            interests=json.loads(row[4]),
            travel_companions=json.loads(row[5]),
            version=row[6],
        )

    async def upsert_profile(self, profile: UserProfile) -> bool:
        """带乐观锁的 upsert，返回是否成功"""
        pool = await self._ensure_pool()
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "UPDATE user_profiles SET dietary_restrictions=%s, "
                    "travel_style=%s, budget_pref_cny=%s, interests=%s, "
                    "travel_companions=%s, version=version+1 "
                    "WHERE user_id=%s AND version=%s",
                    (
                        json.dumps(profile.dietary_restrictions, ensure_ascii=False),
                        profile.travel_style, profile.budget_pref_cny,
                        json.dumps(profile.interests, ensure_ascii=False),
                        json.dumps(profile.travel_companions, ensure_ascii=False),
                        profile.user_id, profile.version,
                    ))
                affected = cur.rowcount
                if affected == 0:
                    # 不存在则插入
                    await cur.execute(
                        "INSERT INTO user_profiles (user_id, dietary_restrictions, "
                        "travel_style, budget_pref_cny, interests, travel_companions, version) "
                        "VALUES (%s,%s,%s,%s,%s,%s,1)",
                        (
                            profile.user_id,
                            json.dumps(profile.dietary_restrictions, ensure_ascii=False),
                            profile.travel_style, profile.budget_pref_cny,
                            json.dumps(profile.interests, ensure_ascii=False),
                            json.dumps(profile.travel_companions, ensure_ascii=False),
                        ))
            await conn.commit()
        return True