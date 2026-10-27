#!/usr/bin/env python3
"""小红书知识库采集器入口"""
import sys
from pathlib import Path

# 确保项目根目录在 sys.path，便于 import scripts.scraper
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.scraper.cli import main

if __name__ == "__main__":
    sys.exit(main())