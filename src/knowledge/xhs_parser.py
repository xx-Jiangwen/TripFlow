"""XHS 采集数据解析（Agent 3）。

把 `data/xhs_travel_dataset/` 的采集快照解析成可检索文档。三条设计约束：

**1. 只读原始快照。** 本模块不写入、不移动、不改名 `data/xhs_travel_dataset/`
下的任何文件。派生索引必须任何时候都能从原始快照重建，所以解析是纯函数，
索引只是缓存。这样"重新导入"永远安全，也不需要"清理脏数据"的运维动作。

**2. 单一解析面：`posts.csv`。** 每个城市还有 `{城市}.md`，但它是从 CSV
渲染出来的展示视图。若两条路径各自解析，字段口径迟早漂移（改了一处忘了
另一处），检索命中与页面显示就会不一致。这里只解析 CSV，`.md` 仅供人看。

**3. 稳定 ID 必须含城市。** 采集数据里有 1 篇笔记被同时挂在兰州和银川
（"国庆兰州银川无广五天游攻略"）——两个城市都是它真实的适用对象。若只
用 note_id 作 ID，第二行会覆盖第一行，银川用户就搜不到这篇。因此 ID 取
``xhs:{城市}:{note_id}``，160 行得到 160 个文档。
"""

import csv
import re
from dataclasses import dataclass, field
from pathlib import Path

from src.knowledge.paths import xhs_dir

# 数据快照日期。写进每条文档的元信息，保证评估结果可追溯到具体数据版本。
SNAPSHOT_DATE = "2026-11-01"

# 索引版本。解析逻辑或字段口径变化时递增，用于判断已建索引是否需要重建。
INDEX_VERSION = "xhs-v1"

# 低信息阈值。低于此字数视为"正文过薄"，不足以作为攻略建议支撑。
# 取 100 字：数据集中位数为 667 字，100 字以下共 18 篇（占 11%），
# 这些笔记的正文多为"快来玩吧""有没有本地人推荐"这类无实质信息的口语。
THIN_TEXT_THRESHOLD = 100

# 取 /explore/ 后的整段路径作为 ID，而不是限制为十六进制字符。
# 真实 ID 目前是 24 位十六进制，但用 `[0-9a-f]+` 会在格式变化时**静默截断**
# 成前缀（例如把 `dup1ab` 截成 `d`），产出一个看似正常却错误的稳定键——
# 不同笔记被截成同一 ID 时会互相覆盖。整段匹配则失败得干脆。
_NOTE_ID_RE = re.compile(r"/explore/([^/?#]+)")


class TextQuality:
    """正文可用性分级。

    存在的意义是**不把空文本伪装成有效建议**。若把 21 字的"相信我，
    西安一日游就这么玩"与 900 字的完整攻略一视同仁地喂给 planner，
    系统就会拿一句口号当依据。

    - ``OK``：正文足够，可作为攻略建议。
    - ``THIN``：有正文但过薄，仅可作为"存在此话题"的线索，不得当依据。
    - ``IMAGE_ONLY``：无正文，只有配图。标记为图片引用，**不假设已完成 OCR**。
    """

    OK = "ok"
    THIN = "thin"
    IMAGE_ONLY = "image_only"


@dataclass
class KnowledgeDoc:
    """一条可检索的知识文档（一篇 XHS 笔记）。"""

    doc_id: str
    city: str
    title: str
    body: str
    author: str = ""
    province: str = ""
    url: str = ""
    note_id: str = ""
    publish_time: str = ""
    tags: list[str] = field(default_factory=list)
    likes: int = 0
    favorites: int = 0
    comments: int = 0
    char_count: int = 0
    image_count: int = 0
    image_dir: str = ""
    text_quality: str = TextQuality.OK
    snapshot_date: str = SNAPSHOT_DATE
    index_version: str = INDEX_VERSION
    source: str = "xhs"

    @property
    def is_usable_advice(self) -> bool:
        """是否可作为攻略建议引用。薄文本与图片型都不算。"""
        return self.text_quality == TextQuality.OK

    @property
    def display_src(self) -> str:
        """人类可读的来源标识，用于在行程里标注出处。

        形如 ``小红书/成都/普通人成都三天两夜旅游攻略（避雷）``。
        为什么不用 URL 当来源：URL 带时效性 xsec_token，会失效；
        用标题+作者可长期回溯（数据说明.md 也建议如此）。
        而为什么仍保留 ID：检索去重与关联需要稳定键，标题会重复。
        """
        label = self.title.strip() or self.note_id
        return f"小红书/{self.city}/{label}" if self.city else f"小红书/{label}"

    def searchable_text(self) -> str:
        """拼出用于向量化与 BM25 的文本。

        标题和话题标签都并入正文：标题常含"三天两夜""避雷"这类
        用户真会搜的词，而标签含大量地点词（如"#玉林路没有尽头"），
        是**结构性最强的景点线索**——只索引正文会丢掉这部分召回。
        """
        parts = [self.title]
        if self.tags:
            parts.append(" ".join(self.tags))
        if self.body:
            parts.append(self.body)
        return "\n".join(p for p in parts if p)

    def to_metadata(self) -> dict:
        """转成可存入向量库的扁平元信息（值必须是标量或标量列表）。

        **空列表必须省略**：Chroma 拒收空 metadata 列表值
        （``Expected metadata list value for key 'tags' to be non-empty``）。
        真实数据里确有笔记无话题标签（如"成都逛吃推荐"），若原样传入会
        让整批索引入库失败——一条笔记的缺失字段不该拖垮全部导入。
        省略后读取侧用 ``.get("tags", [])`` 兜底，语义不变。
        """
        meta = {
            "doc_id": self.doc_id,
            "city": self.city,
            "province": self.province,
            "title": self.title,
            "author": self.author,
            "url": self.url,
            "note_id": self.note_id,
            "publish_time": self.publish_time,
            "likes": self.likes,
            "favorites": self.favorites,
            "comments": self.comments,
            "char_count": self.char_count,
            "image_count": self.image_count,
            "image_dir": self.image_dir,
            "text_quality": self.text_quality,
            "snapshot_date": self.snapshot_date,
            "index_version": self.index_version,
            "source": self.source,
        }
        if self.tags:
            meta["tags"] = list(self.tags)
        return meta


def _to_int(value: str | None) -> int:
    """把 CSV 里的互动数转成 int。

    采集已把"1.2万"折算为 12000，但空值存在，非数字也不该让整行报废——
    互动数只是排序参考，缺失时记 0 比丢弃整篇笔记合理。
    """
    try:
        return int(str(value or "0").strip() or 0)
    except (ValueError, TypeError):
        return 0


def _parse_tags(raw: str | None) -> list[str]:
    """解析话题标签。

    CSV 里以 ``#话题 #话题`` 形式存放（含全角/半角混用），
    按 ``#`` 切分后去空白。保留原始词不做归一化——归一化会引入
    映射表维护成本，而检索侧靠向量相似度已能容忍同义表达。
    """
    if not raw:
        return []
    parts = [seg.strip() for seg in str(raw).split("#")]
    return [p for p in parts if p]


def classify_text_quality(body: str, image_count: int) -> str:
    """判定正文可用性。"""
    text = (body or "").strip()
    if not text:
        return TextQuality.IMAGE_ONLY if image_count > 0 else TextQuality.THIN
    if len(text) < THIN_TEXT_THRESHOLD:
        return TextQuality.THIN
    return TextQuality.OK


def extract_note_id(url: str | None) -> str:
    """从笔记 URL 提取稳定 ID。

    URL 形如 ``https://www.xiaohongshu.com/explore/{id}?xsec_token=...``。
    取 path 里的 ID 而非整条 URL：``xsec_token`` 是时效性签名，会失效，
    不能进稳定键。
    """
    m = _NOTE_ID_RE.search(url or "")
    return m.group(1) if m else ""


def parse_post_row(row: dict) -> KnowledgeDoc | None:
    """把一行 CSV 记录解析成 KnowledgeDoc。

    返回 ``None`` 表示该行缺少必要字段（城市或 ID），无法建立稳定归属——
    宁可不索引，也不要用伪造的 ID 建一条无法回溯的记录。
    """
    city = (row.get("城市") or "").strip()
    note_id = extract_note_id(row.get("原文链接"))
    if not city or not note_id:
        return None

    body = (row.get("正文全文") or "").strip()
    image_count = _to_int(row.get("配图数"))
    char_count = _to_int(row.get("字数")) or len(body)

    return KnowledgeDoc(
        doc_id=f"xhs:{city}:{note_id}",
        city=city,
        province=(row.get("省份") or "").strip(),
        title=(row.get("标题") or "").strip(),
        body=body,
        author=(row.get("作者") or "").strip(),
        url=(row.get("原文链接") or "").strip(),
        note_id=note_id,
        publish_time=(row.get("发布时间") or "").strip(),
        tags=_parse_tags(row.get("话题标签")),
        likes=_to_int(row.get("点赞")),
        favorites=_to_int(row.get("收藏")),
        comments=_to_int(row.get("评论")),
        char_count=char_count,
        image_count=image_count,
        image_dir=(row.get("配图目录") or "").strip(),
        text_quality=classify_text_quality(body, image_count),
    )


def default_dataset_path() -> Path:
    return xhs_dir()


def load_xhs_docs(dataset_dir: str | Path | None = None) -> list[KnowledgeDoc]:
    """加载全部 XHS 笔记。

    以只读方式打开原始快照；重复调用不会产生副作用，因此可安全地
    在每次建索引时调用，不需要"增量导入状态"这类额外机制。

    Raises:
        FileNotFoundError: 快照缺失时明确报错。静默返回空列表会让上游
            以为"这个城市没有攻略"，而真相是数据没装——两者对用户的
            含义完全相反。
    """
    base = Path(dataset_dir) if dataset_dir else default_dataset_path()
    posts = base / "posts.csv"
    if not posts.exists():
        raise FileNotFoundError(f"XHS 采集快照不存在: {posts}")

    docs: list[KnowledgeDoc] = []
    seen: set[str] = set()
    # utf-8-sig：CSV 带 BOM，不剥离会让首列名变成 "﻿编号"
    with posts.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            doc = parse_post_row(row)
            if doc is None:
                continue
            # 同一 (城市, note_id) 重复出现时保留首次：真实数据中同一篇
            # 笔记可能因采集重跑被记录两次，重复索引会让它在检索结果里
            # 占据多个名额，挤压其他笔记。
            if doc.doc_id in seen:
                continue
            seen.add(doc.doc_id)
            docs.append(doc)
    return docs
