"""采集器配置"""
from pathlib import Path

# 项目根目录（scripts/ 的上一级）
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
OUTPUT_ROOT = PROJECT_ROOT / "data" / "raw" / "xiaohongshu"

# 默认目标城市
DEFAULT_CITIES = ["成都", "杭州", "西安", "重庆"]

# 反爬延迟（秒）
MIN_DELAY = 1.0
MAX_DELAY = 3.0

# 每页最大采集条数
MAX_NOTES_PER_CITY = 20

# 搜索关键词模板
SEARCH_KEYWORDS = ["攻略", "旅游攻略", "美食推荐", "景点推荐", "避坑"]